package com.terrazim.atak

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.URI
import java.util.UUID
import java.util.zip.ZipInputStream

/**
 * Thrown when a Mission Data Package `.zip` violates Zip-Slip path sanitization,
 * entry count limits, or streaming decompression size caps (Zip Bomb protection).
 */
class ZipSecurityException(message: String) : IOException(message)

/**
 * Pure-Kotlin P0 security guardrails for the ATAK TerraZIM plugin:
 * 1. Air-gapped WebView virtual origin enforcement (`https://terrazim.local` only) and
 *    offline-safe HTTP security headers (`X-Content-Type-Options`, strict `Content-Security-Policy`).
 * 2. Mission Data Package Zip-Slip path validation and bounded streaming decompression caps
 *    (Zip Bomb protection).
 * 3. `AtakBridge` coordinate/zoom bounds and CoT XML payload validation.
 * 4. Mission Slicer URL scheme validation aligned with `res/xml/network_security_config.xml`.
 *
 * Kept in `elevation-core` so every guardrail is directly exercised by JVM unit tests.
 */
object AtakSecurityGuard {

    const val VIRTUAL_SCHEME = "https"
    const val VIRTUAL_HOST = "terrazim.local"
    const val VIRTUAL_ORIGIN = "$VIRTUAL_SCHEME://$VIRTUAL_HOST"
    const val VIRTUAL_ORIGIN_ROOT = "$VIRTUAL_ORIGIN/"

    /**
     * Strict offline CSP blocking all external `connect-src`, `img-src`, `script-src`, and
     * framing/form exfiltration while keeping MapLibre GL JS v5 (Blob workers, inline styles,
     * data/blob raster & sprite URIs) fully functional on `https://terrazim.local/`.
     */
    const val OFFLINE_VIEWER_CSP =
        "default-src 'self'; " +
            "script-src 'self'; " +
            "style-src 'self' 'unsafe-inline'; " +
            "img-src 'self' data: blob:; " +
            "font-src 'self' data:; " +
            "connect-src 'self' blob: data:; " +
            "worker-src 'self' blob:; " +
            "child-src 'self' blob:; " +
            "object-src 'none'; " +
            "base-uri 'none'; " +
            "form-action 'none'; " +
            "frame-ancestors 'none'"

    const val MAX_ZIP_ENTRIES = 256
    const val MAX_SINGLE_ZIM_BYTES = 8L * 1024L * 1024L * 1024L
    const val MAX_TOTAL_EXTRACTED_BYTES = 16L * 1024L * 1024L * 1024L
    const val MAX_MISSION_ZIP_DOWNLOAD_BYTES = 16L * 1024L * 1024L * 1024L
    const val MAX_ESTIMATE_RESPONSE_BYTES = 2L * 1024L * 1024L
    const val MAX_COT_XML_BYTES = 16 * 1024
    const val MIN_PAN_ZOOM = 0.0
    const val MAX_PAN_ZOOM = 22.0

    private const val COPY_BUFFER_BYTES = 64 * 1024

    fun isAllowedVirtualOrigin(
        scheme: String?,
        host: String?,
        port: Int = -1,
        userInfo: String? = null
    ): Boolean {
        if (!VIRTUAL_SCHEME.equals(scheme, ignoreCase = true)) return false
        if (!VIRTUAL_HOST.equals(host, ignoreCase = true)) return false
        if (port != -1 && port != 443) return false
        if (!userInfo.isNullOrEmpty()) return false
        return true
    }

    fun isAllowedVirtualUrlString(url: String?): Boolean {
        if (url.isNullOrBlank()) return false
        return try {
            val uri = URI(url.trim())
            isAllowedVirtualOrigin(uri.scheme, uri.host, uri.port, uri.userInfo)
        } catch (_: Exception) {
            false
        }
    }

    /**
     * Builds hardened response headers for virtual `https://terrazim.local/` WebView responses.
     * Core offline security headers are applied last so callers cannot accidentally drop them.
     */
    fun buildOfflineSecurityHeaders(
        extraHeaders: Map<String, String> = emptyMap()
    ): Map<String, String> {
        val headers = LinkedHashMap<String, String>()
        headers.putAll(extraHeaders)
        headers["Access-Control-Allow-Origin"] = VIRTUAL_ORIGIN
        headers["X-Content-Type-Options"] = "nosniff"
        headers["Content-Security-Policy"] = OFFLINE_VIEWER_CSP
        headers["Referrer-Policy"] = "no-referrer"
        headers["Cache-Control"] = "no-store"
        return headers
    }

    /**
     * Validates Mission Slicer base URLs against `network_security_config.xml`:
     * HTTPS is allowed for any valid host; cleartext HTTP is permitted strictly for loopback.
     */
    fun isAllowedSlicerBaseUrl(urlString: String?): Boolean {
        if (urlString.isNullOrBlank()) return false
        val uri = try {
            URI(urlString.trim())
        } catch (_: Exception) {
            return false
        }
        val scheme = uri.scheme?.lowercase() ?: return false
        val host = uri.host?.lowercase()?.trim('[', ']') ?: return false
        if (host.isEmpty() || !uri.userInfo.isNullOrEmpty()) return false
        return when (scheme) {
            "https" -> true
            "http" -> host == "localhost" || host == "127.0.0.1" || host == "::1"
            else -> false
        }
    }

    fun isValidPanCoordinates(lat: Double, lon: Double): Boolean {
        return lat.isFinite() && lon.isFinite() && lat in -90.0..90.0 && lon in -180.0..180.0
    }

    fun isValidPanZoom(zoom: Double): Boolean {
        return zoom.isFinite() && zoom in MIN_PAN_ZOOM..MAX_PAN_ZOOM
    }

    /**
     * Pre-validates CoT XML received across `AtakBridge` before handing it to `CotEvent.parse`:
     * rejects oversized payloads, NUL bytes, and XML `<!DOCTYPE` / `<!ENTITY` constructs (XXE).
     */
    fun isSafeCotXmlPayload(cotXml: String?): Boolean {
        if (cotXml.isNullOrBlank()) return false
        if (cotXml.contains('\u0000')) return false
        val bytes = cotXml.toByteArray(Charsets.UTF_8)
        if (bytes.size > MAX_COT_XML_BYTES) return false
        val lower = cotXml.lowercase()
        if (lower.contains("<!doctype") || lower.contains("<!entity")) return false
        if (!lower.contains("<event")) return false
        return true
    }

    /**
     * Validates a raw ZIP entry path against Zip-Slip traversal, absolute paths,
     * drive-letter prefixes, NUL bytes, and ASCII control characters.
     */
    fun isSafeZipEntryPath(rawEntryName: String): Boolean {
        if (rawEntryName.isBlank()) return false
        if (rawEntryName.any { it == '\u0000' || it.code < 0x20 || it.code == 0x7F }) return false
        if (rawEntryName.startsWith("/") || rawEntryName.startsWith("\\")) return false
        if (rawEntryName.contains(':')) return false
        val normalized = rawEntryName.replace('\\', '/')
        val segments = normalized.split('/').filter { it.isNotEmpty() }
        if (segments.isEmpty()) return false
        if (segments.any { it == ".." || it == "." || it.contains("..") }) return false
        return true
    }

    /**
     * Validates `rawEntryName` with [isSafeZipEntryPath] and returns the safe leaf filename
     * (rejecting hidden leading-dot filenames).
     */
    fun sanitizeZipEntryFileName(rawEntryName: String): String? {
        if (!isSafeZipEntryPath(rawEntryName)) return null
        val normalized = rawEntryName.replace('\\', '/').trimEnd('/')
        val baseName = normalized.substringAfterLast('/')
        if (baseName.isBlank() || baseName.startsWith(".") || baseName.contains("..")) return null
        return baseName
    }

    /**
     * Resolves `safeFileName` directly inside `destDir` and verifies the canonical path stays
     * strictly within `destDir`.
     */
    fun resolveSafeChildFile(destDir: File, safeFileName: String): File? {
        val checked = sanitizeZipEntryFileName(safeFileName) ?: return null
        if (checked != safeFileName) return null
        val destCanonical = try {
            destDir.canonicalPath
        } catch (_: Exception) {
            return null
        }
        val outFile = File(destDir, checked)
        val outCanonical = try {
            outFile.canonicalPath
        } catch (_: Exception) {
            return null
        }
        val prefix = if (destCanonical.endsWith(File.separator)) destCanonical else "$destCanonical${File.separator}"
        return if (outCanonical.startsWith(prefix)) outFile else null
    }

    /**
     * Streams bytes from [input] to [output] while enforcing a strict [maxBytes] ceiling.
     * Throws [ZipSecurityException] immediately once more than [maxBytes] bytes are read,
     * preventing unbounded decompression (Zip Bomb) or unbounded HTTP body writes.
     */
    fun copyBounded(input: InputStream, output: OutputStream, maxBytes: Long): Long {
        require(maxBytes >= 0L) { "maxBytes must be non-negative" }
        val buffer = ByteArray(COPY_BUFFER_BYTES)
        var total = 0L
        while (true) {
            val remaining = maxBytes - total
            val toRead = minOf(buffer.size.toLong(), remaining + 1L).toInt()
            val n = input.read(buffer, 0, toRead)
            if (n < 0) break
            total += n
            if (total > maxBytes) {
                throw ZipSecurityException("Stream exceeded maximum allowed size of $maxBytes bytes")
            }
            output.write(buffer, 0, n)
        }
        return total
    }

    fun readBoundedUtf8(input: InputStream, maxBytes: Long = MAX_ESTIMATE_RESPONSE_BYTES): String {
        val baos = ByteArrayOutputStream()
        copyBounded(input, baos, maxBytes)
        return baos.toString(Charsets.UTF_8.name())
    }

    /**
     * Atomically extracts `*.zim` entries from [zipFile] into [destDir] with:
     * - Zip-Slip validation on EVERY entry in the archive (rejecting `..`, leading `/`, `\`, `:`)
     * - Entry count cap ([maxEntries])
     * - Per-entry ([maxSingleEntryBytes]) and cumulative ([maxTotalBytes]) streaming size caps
     * - Atomic `.tmp` -> `fd.sync()` -> `renameTo` writes with guaranteed `.tmp` cleanup on error.
     */
    fun extractZimsSafely(
        zipFile: File,
        destDir: File,
        maxSingleEntryBytes: Long = MAX_SINGLE_ZIM_BYTES,
        maxTotalBytes: Long = MAX_TOTAL_EXTRACTED_BYTES,
        maxEntries: Int = MAX_ZIP_ENTRIES
    ): List<File> {
        if (!zipFile.isFile) return emptyList()
        destDir.mkdirs()
        val staged = mutableListOf<Pair<File, File>>()
        var entryCount = 0
        var totalExtractedBytes = 0L

        try {
            ZipInputStream(zipFile.inputStream().buffered()).use { zis ->
                var entry = zis.nextEntry
                while (entry != null) {
                    entryCount += 1
                    if (entryCount > maxEntries) {
                        throw ZipSecurityException("ZIP archive exceeded max entry limit ($maxEntries)")
                    }
                    if (!isSafeZipEntryPath(entry.name)) {
                        throw ZipSecurityException("Blocked Zip-Slip entry path: ${entry.name}")
                    }
                    if (!entry.isDirectory && entry.name.endsWith(".zim", ignoreCase = true)) {
                        val safeName = sanitizeZipEntryFileName(entry.name)
                            ?: throw ZipSecurityException("Rejected unsafe .zim entry name: ${entry.name}")
                        val outFile = resolveSafeChildFile(destDir, safeName)
                            ?: throw ZipSecurityException("Blocked Zip-Slip target outside destination: ${entry.name}")

                        val declaredSize = entry.size
                        if (declaredSize > maxSingleEntryBytes ||
                            (declaredSize > 0L && totalExtractedBytes + declaredSize > maxTotalBytes)
                        ) {
                            throw ZipSecurityException(
                                "ZIP entry ${entry.name} declared size ($declaredSize bytes) exceeds safety cap"
                            )
                        }

                        val remainingTotal = (maxTotalBytes - totalExtractedBytes).coerceAtLeast(0L)
                        val entryCap = minOf(maxSingleEntryBytes, remainingTotal)
                        val tmpFile = File(destDir, ".${safeName}.${UUID.randomUUID()}.tmp")
                        staged.add(tmpFile to outFile)
                        val written = FileOutputStream(tmpFile).use { fos ->
                            val count = copyBounded(zis, fos, entryCap)
                            fos.fd.sync()
                            count
                        }
                        totalExtractedBytes += written
                    }
                    zis.closeEntry()
                    entry = zis.nextEntry
                }
            }
            val extracted = mutableListOf<File>()
            for ((tmpFile, outFile) in staged) {
                if (!tmpFile.renameTo(outFile)) {
                    outFile.delete()
                    if (!tmpFile.renameTo(outFile)) {
                        throw IOException("Atomic rename failed for ${outFile.name}")
                    }
                }
                extracted.add(outFile)
            }
            return extracted
        } catch (ex: Exception) {
            for ((tmpFile, _) in staged) {
                tmpFile.delete()
            }
            throw ex
        }
    }
}
