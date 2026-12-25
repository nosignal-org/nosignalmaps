package org.nosignalmaps.app

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.wifi.SoftApConfiguration
import android.net.wifi.WifiManager
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import java.net.Inet4Address
import java.net.NetworkInterface
import java.util.Collections

/**
 * Manages an ephemeral Android `WifiManager.startLocalOnlyHotspot()` session (API 26+)
 * for zero-SIM, zero-cell Field Mission Drop (NoSignalDrop) peer transfers.
 *
 * Enforces mobile share guardrails:
 * - Auto-stops after 600 seconds of inactivity.
 * - Refuses to start or auto-stops when battery is below 20% and not charging.
 * - Holds `WifiLock` and partial `WakeLock` strictly while a drop session is active.
 */
class NoSignalDropHotspotManager(context: Context) {

    data class HotspotSessionInfo(
        val ssid: String,
        val password: String,
        val security: String,
        val gatewayIp: String,
        val wifiTuple: List<String>,
        val wifiQrString: String,
        val startedElapsedMs: Long
    )

    data class BatteryState(
        val batteryPct: Int,
        val isCharging: Boolean,
        val hasReading: Boolean
    )

    data class GuardrailResult(
        val allowSeeding: Boolean,
        val shouldStop: Boolean,
        val reasons: List<String>,
        val warnings: List<String>,
        val idleSeconds: Long,
        val batteryPct: Int,
        val isCharging: Boolean
    )

    data class NetworkState(
        val onSharedLan: Boolean,
        val hasCellSignal: Boolean
    )

    data class InterfaceAddressEntry(
        val interfaceName: String,
        val ipv4Address: String
    )

    private val appContext: Context = context.applicationContext
    private val wifiManager: WifiManager? =
        appContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
    private val powerManager: PowerManager? =
        appContext.getSystemService(Context.POWER_SERVICE) as? PowerManager
    private val connectivityManager: ConnectivityManager? =
        appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
    private val mainHandler = Handler(Looper.getMainLooper())
    private val lock = Any()

    private var reservation: WifiManager.LocalOnlyHotspotReservation? = null
    private var activeSession: HotspotSessionInfo? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var starting: Boolean = false
    private var lastActivityElapsedMs: Long = 0L

    @Volatile
    var onAutoStopped: ((reason: String) -> Unit)? = null

    private val guardrailRunnable = object : Runnable {
        override fun run() {
            val stopReason: String? = synchronized(lock) {
                if (activeSession == null) return@synchronized null
                val idleSeconds = getIdleSecondsLocked()
                val battery = getBatteryState(appContext)
                val result = evaluateGuardrails(idleSeconds, battery.batteryPct, battery.isCharging)
                if (result.shouldStop) {
                    result.reasons.firstOrNull() ?: "guardrail_triggered"
                } else {
                    mainHandler.postDelayed(this, GUARDRAIL_POLL_INTERVAL_MS)
                    null
                }
            }
            if (stopReason != null) {
                stopHotspot(stopReason)
                onAutoStopped?.invoke(stopReason)
            }
        }
    }

    fun isActive(): Boolean = synchronized(lock) { activeSession != null }

    fun getActiveSession(): HotspotSessionInfo? = synchronized(lock) { activeSession }

    fun getIdleSeconds(): Long = synchronized(lock) { getIdleSecondsLocked() }

    private fun getIdleSecondsLocked(): Long {
        if (activeSession == null || lastActivityElapsedMs <= 0L) return 0L
        return ((SystemClock.elapsedRealtime() - lastActivityElapsedMs) / 1000L).coerceAtLeast(0L)
    }

    fun recordActivity() {
        synchronized(lock) {
            if (activeSession != null) {
                lastActivityElapsedMs = SystemClock.elapsedRealtime()
            }
        }
    }

    fun startHotspot(
        onStarted: (HotspotSessionInfo) -> Unit,
        onError: (code: String, message: String) -> Unit
    ) {
        val battery = getBatteryState(appContext)
        val preflight = evaluateGuardrails(
            idleSeconds = 0L,
            batteryPct = battery.batteryPct,
            isCharging = battery.isCharging
        )
        if (!preflight.allowSeeding) {
            val reason = preflight.reasons.firstOrNull() ?: "low_battery_under_20pct"
            onError(
                "GUARDRAIL_BLOCKED",
                "Cannot start field drop hotspot ($reason: ${battery.batteryPct}%, charging=${battery.isCharging})"
            )
            return
        }

        val wm = wifiManager
        if (wm == null) {
            onError("WIFI_UNAVAILABLE", "WifiManager system service unavailable")
            return
        }

        val alreadyActive: HotspotSessionInfo? = synchronized(lock) {
            val existing = activeSession
            if (existing != null) {
                existing
            } else if (starting) {
                onError("HOTSPOT_STARTING", "LocalOnlyHotspot start is already in progress")
                return
            } else {
                starting = true
                null
            }
        }
        if (alreadyActive != null) {
            onStarted(alreadyActive)
            return
        }

        try {
            wm.startLocalOnlyHotspot(
                object : WifiManager.LocalOnlyHotspotCallback() {
                    override fun onStarted(hotspotReservation: WifiManager.LocalOnlyHotspotReservation) {
                        val creds = extractCredentials(hotspotReservation)
                        if (creds.ssid.isBlank()) {
                            runCatching { hotspotReservation.close() }
                            synchronized(lock) {
                                starting = false
                                releaseLocksLocked()
                            }
                            onError("HOTSPOT_EMPTY_SSID", "LocalOnlyHotspot started without a valid SSID")
                            return
                        }

                        resolveHotspotGatewayIpWithRetry(
                            hotspotReservation = hotspotReservation,
                            onResolved = { gatewayIp ->
                                val tuple = formatCompactWifiTuple(creds.ssid, creds.password, creds.security)
                                val qrString = formatWifiQrString(creds.ssid, creds.password, creds.security)
                                val now = SystemClock.elapsedRealtime()
                                val info = HotspotSessionInfo(
                                    ssid = creds.ssid,
                                    password = creds.password,
                                    security = creds.security,
                                    gatewayIp = gatewayIp,
                                    wifiTuple = tuple,
                                    wifiQrString = qrString,
                                    startedElapsedMs = now
                                )

                                val stillStarting = synchronized(lock) {
                                    if (!starting) {
                                        false
                                    } else {
                                        starting = false
                                        reservation = hotspotReservation
                                        activeSession = info
                                        lastActivityElapsedMs = now
                                        acquireLocksLocked()
                                        scheduleGuardrailCheckLocked()
                                        true
                                    }
                                }
                                if (stillStarting) {
                                    onStarted(info)
                                } else {
                                    runCatching { hotspotReservation.close() }
                                }
                            }
                        )
                    }

                    override fun onStopped() {
                        val hadSession = synchronized(lock) {
                            val active = activeSession != null
                            teardownLocked()
                            active
                        }
                        if (hadSession) {
                            onAutoStopped?.invoke("system_stopped")
                        }
                    }

                    override fun onFailed(reason: Int) {
                        synchronized(lock) {
                            starting = false
                            teardownLocked()
                        }
                        onError("HOTSPOT_FAILED", hotspotFailureMessage(reason))
                    }
                },
                mainHandler
            )
        } catch (se: SecurityException) {
            synchronized(lock) {
                starting = false
                releaseLocksLocked()
            }
            onError(
                "PERMISSION_DENIED",
                se.message ?: "Missing NEARBY_WIFI_DEVICES or location permission for LocalOnlyHotspot"
            )
        } catch (ise: IllegalStateException) {
            synchronized(lock) {
                starting = false
                releaseLocksLocked()
            }
            onError(
                "HOTSPOT_ILLEGAL_STATE",
                ise.message ?: "LocalOnlyHotspot cannot start in current device state"
            )
        }
    }

    fun stopHotspot(reason: String = "user_stopped"): Boolean {
        val wasActive: Boolean = synchronized(lock) {
            val active = activeSession != null || reservation != null || starting
            starting = false
            teardownLocked()
            active
        }
        return wasActive
    }

    fun getNetworkState(): NetworkState {
        val cm = connectivityManager ?: return NetworkState(onSharedLan = false, hasCellSignal = false)
        var onWifiLan = false
        var hasCell = false
        val activeNetwork = cm.activeNetwork
        if (activeNetwork != null) {
            val caps = cm.getNetworkCapabilities(activeNetwork)
            if (caps != null) {
                onWifiLan = caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
                    caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
                hasCell = caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)
            }
        }
        return NetworkState(onSharedLan = onWifiLan, hasCellSignal = hasCell)
    }

    fun evaluateCurrentGuardrails(): GuardrailResult {
        val battery = getBatteryState(appContext)
        val idleSeconds = getIdleSeconds()
        return evaluateGuardrails(idleSeconds, battery.batteryPct, battery.isCharging)
    }

    fun release() {
        stopHotspot("released")
        onAutoStopped = null
    }

    private fun teardownLocked() {
        mainHandler.removeCallbacks(guardrailRunnable)
        val res = reservation
        reservation = null
        activeSession = null
        lastActivityElapsedMs = 0L
        if (res != null) {
            runCatching { res.close() }
        }
        releaseLocksLocked()
    }

    private fun scheduleGuardrailCheckLocked() {
        mainHandler.removeCallbacks(guardrailRunnable)
        mainHandler.postDelayed(guardrailRunnable, GUARDRAIL_POLL_INTERVAL_MS)
    }

    private fun acquireLocksLocked() {
        val wm = wifiManager
        if (wm != null && wifiLock == null) {
            val lockMode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                WifiManager.WIFI_MODE_FULL_LOW_LATENCY
            } else {
                @Suppress("DEPRECATION")
                WifiManager.WIFI_MODE_FULL_HIGH_PERF
            }
            wifiLock = wm.createWifiLock(lockMode, WIFI_LOCK_TAG).apply {
                setReferenceCounted(false)
                runCatching { acquire() }
            }
        }

        val pm = powerManager
        if (pm != null && wakeLock == null) {
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, WAKE_LOCK_TAG).apply {
                setReferenceCounted(false)
                // Bounded timeout prevents stuck wake lock if the process terminates abnormally.
                runCatching { acquire((IDLE_AUTO_STOP_SECONDS + 30L) * 1000L) }
            }
        }
    }

    private fun releaseLocksLocked() {
        wifiLock?.let { lock ->
            if (lock.isHeld) {
                runCatching { lock.release() }
            }
        }
        wifiLock = null

        wakeLock?.let { lock ->
            if (lock.isHeld) {
                runCatching { lock.release() }
            }
        }
        wakeLock = null
    }

    private data class HotspotCredentials(
        val ssid: String,
        val password: String,
        val security: String
    )

    private fun extractCredentials(
        reservation: WifiManager.LocalOnlyHotspotReservation
    ): HotspotCredentials {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val config: SoftApConfiguration = reservation.softApConfiguration
            val ssid = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                val rawBytes = config.wifiSsid?.bytes
                if (rawBytes != null && rawBytes.isNotEmpty()) {
                    String(rawBytes, Charsets.UTF_8)
                } else {
                    @Suppress("DEPRECATION")
                    config.ssid.orEmpty()
                }
            } else {
                @Suppress("DEPRECATION")
                config.ssid.orEmpty()
            }
            val password = config.passphrase.orEmpty()
            val security = when (config.securityType) {
                SoftApConfiguration.SECURITY_TYPE_OPEN -> "nopass"
                SoftApConfiguration.SECURITY_TYPE_WPA3_SAE -> "WPA3"
                SoftApConfiguration.SECURITY_TYPE_WPA3_SAE_TRANSITION -> "WPA2"
                SoftApConfiguration.SECURITY_TYPE_WPA2_PSK -> "WPA2"
                else -> if (password.isEmpty()) "nopass" else "WPA2"
            }
            HotspotCredentials(ssid = ssid, password = password, security = security)
        } else {
            @Suppress("DEPRECATION")
            val legacy = reservation.wifiConfiguration
            val ssid = legacy?.SSID?.removeSurrounding("\"").orEmpty()
            val password = legacy?.preSharedKey?.removeSurrounding("\"").orEmpty()
            val security = if (password.isEmpty()) "nopass" else "WPA2"
            HotspotCredentials(ssid = ssid, password = password, security = security)
        }
    }

    private fun resolveHotspotGatewayIpWithRetry(
        hotspotReservation: WifiManager.LocalOnlyHotspotReservation,
        onResolved: (String) -> Unit
    ) {
        var attempt = 0
        val runnable = object : Runnable {
            override fun run() {
                val cancelled = synchronized(lock) { !starting }
                if (cancelled) {
                    runCatching { hotspotReservation.close() }
                    return
                }
                val resolved = selectHotspotGatewayIp(collectInterfaceAddresses())
                if (resolved != null) {
                    onResolved(resolved)
                    return
                }
                attempt += 1
                if (attempt >= GATEWAY_IP_MAX_ATTEMPTS) {
                    onResolved(DEFAULT_GATEWAY_IP)
                    return
                }
                mainHandler.postDelayed(this, GATEWAY_IP_RETRY_INTERVAL_MS)
            }
        }
        runnable.run()
    }

    private fun collectInterfaceAddresses(): List<InterfaceAddressEntry> {
        val entries = mutableListOf<InterfaceAddressEntry>()
        try {
            val interfaces = NetworkInterface.getNetworkInterfaces() ?: return entries
            for (iface in Collections.list(interfaces)) {
                if (!iface.isUp || iface.isLoopback) continue
                for (addr in Collections.list(iface.inetAddresses)) {
                    if (addr is Inet4Address && !addr.isLoopbackAddress && addr.isSiteLocalAddress) {
                        val ip = addr.hostAddress
                        if (!ip.isNullOrBlank()) {
                            entries.add(InterfaceAddressEntry(iface.name, ip))
                        }
                    }
                }
            }
        } catch (_: Exception) {
            return entries
        }
        return entries
    }

    private fun hotspotFailureMessage(reason: Int): String = when (reason) {
        WifiManager.LocalOnlyHotspotCallback.ERROR_NO_CHANNEL ->
            "No Wi-Fi channel available for LocalOnlyHotspot"
        WifiManager.LocalOnlyHotspotCallback.ERROR_INCOMPATIBLE_MODE ->
            "Device Wi-Fi mode is incompatible with LocalOnlyHotspot"
        WifiManager.LocalOnlyHotspotCallback.ERROR_TETHERING_DISALLOWED ->
            "LocalOnlyHotspot is disallowed by device policy"
        WifiManager.LocalOnlyHotspotCallback.ERROR_GENERIC ->
            "LocalOnlyHotspot failed to start (generic error)"
        else -> "LocalOnlyHotspot failed to start (code=$reason)"
    }

    companion object {
        const val IDLE_AUTO_STOP_SECONDS = 600L
        const val MIN_BATTERY_PCT = 20
        const val DEFAULT_GATEWAY_IP = "192.168.43.1"
        const val GATEWAY_IP_RETRY_INTERVAL_MS = 200L
        const val GATEWAY_IP_MAX_WAIT_MS = 3_000L
        const val GATEWAY_IP_MAX_ATTEMPTS = (GATEWAY_IP_MAX_WAIT_MS / GATEWAY_IP_RETRY_INTERVAL_MS).toInt()

        private const val GUARDRAIL_POLL_INTERVAL_MS = 15_000L
        private const val WIFI_LOCK_TAG = "nosignalmaps:NoSignalDropHotspotWifiLock"
        private const val WAKE_LOCK_TAG = "nosignalmaps:NoSignalDropHotspotWakeLock"

        /**
         * Selects the active SoftAP / LocalOnlyHotspot gateway IP (`192.168.x.1`) from active
         * network interfaces, preferring dedicated AP interfaces (`ap*`, `swlan*`, `softap*`,
         * `wlan1`/`wlan2`, `p2p*`) over a client STA Wi-Fi IP (`wlan0`, e.g. `10.0.0.42`).
         * Returns `null` if the AP interface has not yet received its IP so callers can retry.
         */
        fun selectHotspotGatewayIp(entries: List<InterfaceAddressEntry>): String? {
            val candidates = mutableListOf<Pair<Int, String>>()
            for (entry in entries) {
                val name = entry.interfaceName.lowercase()
                val ip = entry.ipv4Address.trim()
                if (ip.isEmpty()) continue
                val isApIface = name.startsWith("ap") || name.startsWith("swlan") ||
                    name.startsWith("softap") || name == "wlan1" || name == "wlan2"
                val is192Gateway = ip.startsWith("192.168.") && ip.endsWith(".1")
                val is192 = ip.startsWith("192.168.")
                val priority = when {
                    isApIface && is192Gateway -> 0
                    isApIface && is192 -> 1
                    isApIface -> 2
                    name.startsWith("p2p") && is192 -> 3
                    name.startsWith("wlan") && is192Gateway -> 4
                    else -> continue
                }
                candidates.add(priority to ip)
            }
            return candidates.minByOrNull { it.first }?.second
        }

        val ALLOWED_WIFI_SECURITY: Set<String> = setOf("WPA2", "WPA3", "WPA", "nopass")

        /**
         * Returns the runtime permission required to call `WifiManager.startLocalOnlyHotspot`:
         * - API 33+ (Android 13+): `NEARBY_WIFI_DEVICES` (`neverForLocation`)
         * - API 26–32 (Android 8–12, including Sonim XP10 Android 12): `ACCESS_FINE_LOCATION`
         */
        fun requiredHotspotPermission(sdkInt: Int = Build.VERSION.SDK_INT): String {
            return if (sdkInt >= Build.VERSION_CODES.TIRAMISU) {
                Manifest.permission.NEARBY_WIFI_DEVICES
            } else {
                Manifest.permission.ACCESS_FINE_LOCATION
            }
        }

        fun getBatteryState(context: Context): BatteryState {
            val appCtx = context.applicationContext
            val intent = appCtx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
            val level = intent?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
            val scale = intent?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
            val status = intent?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
            val plugged = intent?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0
            val bm = appCtx.getSystemService(Context.BATTERY_SERVICE) as? BatteryManager

            val hasStickyReading = level >= 0 && scale > 0
            val batteryPct = if (hasStickyReading) {
                ((level * 100.0) / scale.toDouble()).toInt().coerceIn(0, 100)
            } else {
                val prop = bm?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: -1
                if (prop in 0..100) prop else 100
            }

            val isCharging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
                status == BatteryManager.BATTERY_STATUS_FULL ||
                plugged != 0 ||
                (bm?.isCharging == true)

            return BatteryState(
                batteryPct = batteryPct,
                isCharging = isCharging,
                hasReading = hasStickyReading || bm != null
            )
        }

        fun evaluateGuardrails(
            idleSeconds: Long,
            batteryPct: Int,
            isCharging: Boolean
        ): GuardrailResult {
            val clampedIdle = idleSeconds.coerceAtLeast(0L)
            val clampedPct = batteryPct.coerceIn(0, 100)
            val idleStop = clampedIdle >= IDLE_AUTO_STOP_SECONDS
            val lowBatteryStop = !isCharging && clampedPct < MIN_BATTERY_PCT

            val reasons = mutableListOf<String>()
            if (idleStop) reasons.add("idle_timeout_600s")
            if (lowBatteryStop) reasons.add("low_battery_under_20pct")

            val warnings = mutableListOf<String>()
            if (isCharging && clampedPct < MIN_BATTERY_PCT) {
                warnings.add("low_battery_charging")
            }

            val shouldStop = idleStop || lowBatteryStop
            return GuardrailResult(
                allowSeeding = !shouldStop,
                shouldStop = shouldStop,
                reasons = reasons,
                warnings = warnings,
                idleSeconds = clampedIdle,
                batteryPct = clampedPct,
                isCharging = isCharging
            )
        }

        fun validateWifiCredentials(ssid: String, password: String, security: String = "WPA2") {
            require(ssid.isNotEmpty()) { "Wi-Fi SSID must be non-empty" }
            require(ssid.length <= 32 && ssid.toByteArray(Charsets.UTF_8).size <= 32) {
                "Wi-Fi SSID must be <= 32 UTF-8 bytes"
            }
            require(!hasControlChars(ssid)) { "Wi-Fi SSID contains disallowed control characters" }
            require(!hasControlChars(password)) { "Wi-Fi password contains disallowed control characters" }
            require(security in ALLOWED_WIFI_SECURITY) { "Unsupported Wi-Fi security: $security" }
            if (security == "nopass") {
                require(password.isEmpty()) { "Wi-Fi password must be empty when security is 'nopass'" }
            } else {
                require(password.isEmpty() || password.length in 8..63) {
                    "Wi-Fi password must be empty or 8..63 characters"
                }
            }
        }

        /**
         * Formats the compact Mission QR `w` tuple: `[ssid, password, security]`.
         */
        fun formatCompactWifiTuple(
            ssid: String,
            password: String,
            security: String = "WPA2"
        ): List<String> {
            validateWifiCredentials(ssid, password, security)
            return listOf(ssid, password, security)
        }

        /**
         * Formats a stock-camera compatible fallback Wi-Fi QR string:
         * `WIFI:T:WPA2;S:...;P:...;;` (or `WIFI:T:nopass;S:...;;`), escaping `\`, `;`, `:`, `,`.
         */
        fun formatWifiQrString(
            ssid: String,
            password: String,
            security: String = "WPA2"
        ): String {
            validateWifiCredentials(ssid, password, security)
            val escapedSsid = escapeWifiQrField(ssid)
            if (security == "nopass") {
                return "WIFI:T:nopass;S:$escapedSsid;;"
            }
            val escapedPass = escapeWifiQrField(password)
            return "WIFI:T:$security;S:$escapedSsid;P:$escapedPass;;"
        }

        fun escapeWifiQrField(value: String): String {
            return value
                .replace("\\", "\\\\")
                .replace(";", "\\;")
                .replace(":", "\\:")
                .replace(",", "\\,")
        }

        private fun hasControlChars(value: String): Boolean {
            return value.any { ch -> ch.code < 32 || ch.code == 127 }
        }
    }
}
