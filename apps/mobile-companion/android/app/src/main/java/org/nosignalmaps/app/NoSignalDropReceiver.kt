package org.nosignalmaps.app

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiNetworkSpecifier
import android.os.Build
import java.io.BufferedOutputStream
import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.InputStream
import java.net.Inet4Address
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * Receiver-side Field Mission Drop (NoSignalDrop) transport and file-safety boundary.
 *
 * - Uses `WifiNetworkSpecifier.Builder` + `ConnectivityManager.requestNetwork(...)` (API 29+)
 *   to auto-join a sender's ephemeral `LocalOnlyHotspot` and bind app traffic without
 *   disrupting cellular connectivity.
 * - Cleanly unregisters callbacks and restores network binding on completion or cancel.
 * - Hard-blocks `personal_tracks*` and path traversal before writing any received file.
 * - Keeps native peer transfers strictly raw `.zim` + `.zim.idx`, isolating `.zip` generation
 *   behind the explicit [exportForAtakZip] boundary.
 */
class NoSignalDropReceiver(context: Context) {

    data class JoinedHotspotInfo(
        val ssid: String,
        val security: String,
        val gatewayIp: String?,
        val bound: Boolean,
        val preservesCellular: Boolean
    )

    private val appContext: Context = context.applicationContext
    private val connectivityManager: ConnectivityManager? =
        appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
    private val lock = Any()

    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private var boundNetwork: Network? = null
    private var joinedInfo: JoinedHotspotInfo? = null

    fun isJoined(): Boolean = synchronized(lock) { boundNetwork != null && joinedInfo != null }

    fun getJoinedInfo(): JoinedHotspotInfo? = synchronized(lock) { joinedInfo }

    fun getBoundNetwork(): Network? = synchronized(lock) { boundNetwork }

    /**
     * Requests a 1-scan peer Wi-Fi connection to the sender's `LocalOnlyHotspot`.
     * Preserves cellular routing outside this app by requesting a Wi-Fi specifier
     * without `NET_CAPABILITY_INTERNET` and binding only this process/socket factory.
     */
    fun joinHotspot(
        ssid: String,
        password: String,
        security: String = "WPA2",
        timeoutMs: Int = DEFAULT_JOIN_TIMEOUT_MS,
        onJoined: (JoinedHotspotInfo) -> Unit,
        onError: (code: String, message: String) -> Unit
    ) {
        try {
            NoSignalDropHotspotManager.validateWifiCredentials(ssid, password, security)
        } catch (iae: IllegalArgumentException) {
            onError("INVALID_WIFI_CREDENTIALS", iae.message ?: "Invalid hotspot credentials")
            return
        }

        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) {
            onError(
                "UNSUPPORTED_API_LEVEL",
                "WifiNetworkSpecifier auto-join requires Android 10 (API 29+); use stock-camera Wi-Fi QR fallback"
            )
            return
        }

        val cm = connectivityManager
        if (cm == null) {
            onError("CONNECTIVITY_UNAVAILABLE", "ConnectivityManager system service unavailable")
            return
        }

        // Clean up any previous session before requesting a new specifier.
        leaveHotspot()

        val specifierBuilder = WifiNetworkSpecifier.Builder().setSsid(ssid)
        when (security) {
            "WPA3" -> {
                if (password.isNotEmpty()) {
                    specifierBuilder.setWpa3Passphrase(password)
                }
            }
            "nopass" -> {
                // Open ephemeral hotspot; no passphrase set.
            }
            else -> {
                if (password.isNotEmpty()) {
                    specifierBuilder.setWpa2Passphrase(password)
                }
            }
        }

        val request = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .setNetworkSpecifier(specifierBuilder.build())
            .build()

        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                val activeCallback = synchronized(lock) { networkCallback === this }
                if (!activeCallback) {
                    return
                }
                val bound = cm.bindProcessToNetwork(network)
                val gatewayIp = resolveGatewayIp(cm, network)
                val info = JoinedHotspotInfo(
                    ssid = ssid,
                    security = security,
                    gatewayIp = gatewayIp,
                    bound = bound,
                    preservesCellular = true
                )
                val accepted = synchronized(lock) {
                    if (networkCallback === this) {
                        boundNetwork = network
                        joinedInfo = info
                        true
                    } else {
                        false
                    }
                }
                if (accepted) {
                    onJoined(info)
                } else if (bound) {
                    runCatching { cm.bindProcessToNetwork(null) }
                }
            }

            override fun onUnavailable() {
                synchronized(lock) {
                    if (networkCallback === this) {
                        clearBindingLocked(cm)
                    }
                }
                onError(
                    "HOTSPOT_UNAVAILABLE",
                    "Could not join hotspot '$ssid' (declined, out of range, or timed out)"
                )
            }

            override fun onLost(network: Network) {
                synchronized(lock) {
                    if (boundNetwork == network) {
                        cm.bindProcessToNetwork(null)
                        boundNetwork = null
                        joinedInfo = null
                    }
                }
            }
        }

        synchronized(lock) {
            networkCallback = callback
        }

        try {
            cm.requestNetwork(request, callback, timeoutMs.coerceIn(5_000, 60_000))
        } catch (se: SecurityException) {
            synchronized(lock) { clearBindingLocked(cm) }
            onError(
                "PERMISSION_DENIED",
                se.message ?: "Missing permission to request peer Wi-Fi network"
            )
        } catch (e: RuntimeException) {
            synchronized(lock) { clearBindingLocked(cm) }
            onError("REQUEST_NETWORK_FAILED", e.message ?: "Failed to request peer Wi-Fi network")
        }
    }

    /**
     * Unbinds process traffic and unregisters the active `NetworkCallback`.
     */
    fun leaveHotspot() {
        val cm = connectivityManager
        synchronized(lock) {
            clearBindingLocked(cm)
        }
    }

    /**
     * Validates and streams a raw native transfer file (`.zim` or `.zim.idx`) into `destDir`.
     * Rejects `personal_tracks*`, path traversal, and `.zip` archives on the native path.
     */
    fun writeReceivedNativeFile(
        destDir: File,
        filename: String,
        input: InputStream,
        append: Boolean = false
    ): File {
        val safeName = validateNativeTransferFilename(filename)
        val targetFile = validateDestinationFile(destDir, safeName)
        val partFile = validateDestinationFile(destDir, "$safeName.part")

        destDir.mkdirs()
        FileOutputStream(partFile, append).use { fos ->
            val buf = ByteArray(STREAM_BUFFER_BYTES)
            while (true) {
                val read = input.read(buf)
                if (read <= 0) break
                fos.write(buf, 0, read)
            }
            fos.flush()
        }

        if (targetFile.exists()) {
            targetFile.delete()
        }
        if (!partFile.renameTo(targetFile)) {
            throw IllegalStateException("Failed to finalize received file: $safeName")
        }
        return targetFile
    }

    private fun clearBindingLocked(cm: ConnectivityManager?) {
        val cb = networkCallback
        val hadBound = boundNetwork != null
        networkCallback = null
        boundNetwork = null
        joinedInfo = null
        if (cm != null) {
            if (hadBound) {
                runCatching { cm.bindProcessToNetwork(null) }
            }
            if (cb != null) {
                try {
                    cm.unregisterNetworkCallback(cb)
                } catch (_: IllegalArgumentException) {
                    // Already unregistered by the platform.
                }
            }
        }
    }

    private fun resolveGatewayIp(cm: ConnectivityManager, network: Network): String? {
        val props = cm.getLinkProperties(network) ?: return null
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            props.dhcpServerAddress?.hostAddress?.let { return it }
        }
        for (route in props.routes) {
            val gw = route.gateway
            if (gw is Inet4Address && !gw.isLoopbackAddress && !gw.isAnyLocalAddress) {
                return gw.hostAddress
            }
        }
        return null
    }

    companion object {
        const val DEFAULT_JOIN_TIMEOUT_MS = 25_000
        private const val STREAM_BUFFER_BYTES = 64 * 1024

        /**
         * Validates that a filename is safe, non-traversing, and never references `personal_tracks*`.
         */
        fun validateSafeTransferFilename(rawFilename: String): String {
            val name = rawFilename.trim()
            if (name.isEmpty()) {
                throw SecurityException("Transfer filename must not be empty")
            }
            if (name.startsWith(".") ||
                name.contains("/") ||
                name.contains("\\") ||
                name.contains("..") ||
                name.contains(":") ||
                name.any { it.code < 32 || it.code == 127 }
            ) {
                throw SecurityException("Path traversal or disallowed characters in filename: $name")
            }
            if (isPersonalTracksFilename(name)) {
                throw SecurityException("Personal tracks archives are strictly blocked from NoSignalDrop: $name")
            }
            return name
        }

        /**
         * Ensures native phone-to-phone transfers remain raw `.zim` or `.zim.idx` files.
         */
        fun validateNativeTransferFilename(rawFilename: String): String {
            val safeName = validateSafeTransferFilename(rawFilename)
            val lower = safeName.lowercase()
            if (!lower.endsWith(".zim") && !lower.endsWith(".zim.idx")) {
                throw SecurityException(
                    "Native NoSignalDrop transfers only accept raw .zim and .zim.idx files (got: $safeName)"
                )
            }
            return safeName
        }

        /**
         * Resolves `filename` strictly inside `baseDir` using canonical path verification.
         */
        fun validateDestinationFile(baseDir: File, rawFilename: String): File {
            val safeName = validateSafeTransferFilename(rawFilename)
            val canonicalBase = baseDir.canonicalFile
            val candidate = File(canonicalBase, safeName).canonicalFile
            if (candidate.parentFile != canonicalBase) {
                throw SecurityException("Resolved destination escapes target directory: $safeName")
            }
            return candidate
        }

        /**
         * Explicit ATAK `.zip` export boundary.
         *
         * Native NoSignalDrop peer transfers NEVER generate `.zip` files. Callers must opt in
         * explicitly via `allowZipExport = true` when exporting a package for ATAK/legacy import.
         */
        fun exportForAtakZip(
            sourceFiles: List<File>,
            outputZip: File,
            allowZipExport: Boolean = false
        ): File {
            if (!allowZipExport) {
                throw IllegalStateException(
                    "ZIP export is isolated behind explicit ATAK export boundary; pass allowZipExport = true"
                )
            }
            require(sourceFiles.isNotEmpty()) { "At least one source file is required for ATAK ZIP export" }

            val safeOutName = validateSafeTransferFilename(outputZip.name)
            require(safeOutName.lowercase().endsWith(".zip")) {
                "ATAK export output must have a .zip extension (got: $safeOutName)"
            }
            val validatedParent = outputZip.canonicalFile.parentFile
                ?: throw SecurityException("Invalid output ZIP parent directory")
            val finalZip = validateDestinationFile(validatedParent, safeOutName)

            val seenEntryNames = mutableSetOf<String>()
            val validatedSources = sourceFiles.map { src ->
                val canonical = src.canonicalFile
                if (!canonical.exists() || !canonical.isFile) {
                    throw IllegalArgumentException("Source file does not exist: ${src.name}")
                }
                val entryName = validateSafeTransferFilename(canonical.name)
                if (!seenEntryNames.add(entryName.lowercase())) {
                    throw IllegalArgumentException("Duplicate entry name in ATAK ZIP export: $entryName")
                }
                canonical to entryName
            }

            validatedParent.mkdirs()
            val tempZip = validateDestinationFile(validatedParent, "$safeOutName.part")
            ZipOutputStream(BufferedOutputStream(FileOutputStream(tempZip))).use { zos ->
                for ((srcFile, entryName) in validatedSources) {
                    zos.putNextEntry(ZipEntry(entryName))
                    FileInputStream(srcFile).use { fis ->
                        fis.copyTo(zos, STREAM_BUFFER_BYTES)
                    }
                    zos.closeEntry()
                }
                zos.finish()
            }

            if (finalZip.exists()) {
                finalZip.delete()
            }
            if (!tempZip.renameTo(finalZip)) {
                throw IllegalStateException("Failed to finalize ATAK ZIP export: $safeOutName")
            }
            return finalZip
        }

        fun isPersonalTracksFilename(name: String): Boolean {
            return name.trim().lowercase().startsWith("personal_tracks")
        }
    }
}
