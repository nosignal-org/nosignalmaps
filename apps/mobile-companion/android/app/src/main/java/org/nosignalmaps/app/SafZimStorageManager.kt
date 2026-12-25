package org.nosignalmaps.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.util.Log
import androidx.documentfile.provider.DocumentFile
import com.getcapacitor.JSObject
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.ConcurrentHashMap

/**
 * Manages zero-copy Android microSD / USB OTG `.zim` storage via Storage Access Framework
 * (`ACTION_OPEN_DOCUMENT_TREE` -> persistent URI permissions -> `ParcelFileDescriptor.detachFd()`
 * -> Rust `register_zim_fd`) as well as automatic scanning of internal & app-private external
 * microSD directories (`getExternalFilesDirs(null)`).
 *
 * Also enforces private-track exclusion (`personal_tracks*`) and FAT32 4 GiB volume warnings.
 */
object SafZimStorageManager {
    private const val TAG = "SafZimStorageManager"
    private const val PREFS_NAME = "nosignal_saf_storage"
    private const val KEY_DIRS_JSON = "persisted_saf_dirs_v1"
    private const val KEY_DELETED_BUNDLED = "deleted_bundled_zims_v1"
    private const val MAX_SCAN_DEPTH = 4
    private const val BUNDLED_COPY_BUFFER_BYTES = 64 * 1024

    /** APK asset folder containing optional pre-bundled `.zim` archives (e.g. `withWorldBasemap` flavor). */
    const val BUNDLED_ZIMS_ASSET_DIR = "bundled_zims"

    /** FAT32 maximum single-file size (4 GiB - 1 byte). */
    const val FAT32_MAX_FILE_BYTES: Long = 4_294_967_295L

    private val bundledProvisionLock = Any()

    data class CandidateZimFile(
        val file: File,
        val idxFile: File?,
        val storageOrigin: String,
        val isExternal: Boolean
    ) {
        val archiveId: String
            get() = file.nameWithoutExtension
    }

    /**
     * Primary writable directory for downloaded `.zim` archives:
     * prefers app-private primary external storage (`getExternalFilesDir(null)/zims`,
     * e.g. `/sdcard/Android/data/org.nosignalmaps.app/files/zims/`), falling back to
     * `filesDir/zims` only when external storage is unavailable.
     */
    fun primaryZimsDir(context: Context): Pair<File, String> {
        val appCtx = context.applicationContext
        val externalPrimary = runCatching { appCtx.getExternalFilesDir(null) }.getOrNull()
        if (externalPrimary != null) {
            val extZims = File(externalPrimary, "zims")
            if (extZims.exists() || runCatching { extZims.mkdirs() }.getOrDefault(false)) {
                return extZims to "internal"
            }
        }
        val internalZims = File(appCtx.filesDir, "zims").apply { runCatching { mkdirs() } }
        return internalZims to "internal"
    }

    /**
     * Deduplicates candidate `.zim` files sharing the same archive ID (case-insensitive stem).
     * Prefers external storage (`getExternalFilesDir`) over internal/bundled (`filesDir/zims`),
     * then newer `lastModified`, then larger file size.
     */
    fun selectPreferredZimCandidates(candidates: List<CandidateZimFile>): List<CandidateZimFile> {
        val bestById = linkedMapOf<String, CandidateZimFile>()
        for (cand in candidates) {
            val key = cand.archiveId.lowercase(Locale.US)
            val prev = bestById[key]
            if (prev == null || isPreferredOver(cand, prev)) {
                bestById[key] = cand
            }
        }
        return bestById.values.toList()
    }

    private fun isPreferredOver(candidate: CandidateZimFile, existing: CandidateZimFile): Boolean {
        if (candidate.isExternal != existing.isExternal) {
            return candidate.isExternal
        }
        val candMod = candidate.file.lastModified()
        val prevMod = existing.file.lastModified()
        if (candMod != prevMod) {
            return candMod > prevMod
        }
        return candidate.file.length() > existing.file.length()
    }

    fun markBundledArchiveDeleted(context: Context, archiveId: String) {
        val key = archiveId.trim().lowercase(Locale.US)
        if (key.isEmpty()) return
        val prefs = context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val current = prefs.getStringSet(KEY_DELETED_BUNDLED, emptySet()).orEmpty().toMutableSet()
        current.add(key)
        prefs.edit().putStringSet(KEY_DELETED_BUNDLED, current).apply()
    }

    fun clearBundledArchiveDeleted(context: Context, archiveId: String) {
        val key = archiveId.trim().lowercase(Locale.US)
        if (key.isEmpty()) return
        val prefs = context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val current = prefs.getStringSet(KEY_DELETED_BUNDLED, emptySet()).orEmpty().toMutableSet()
        if (current.remove(key)) {
            prefs.edit().putStringSet(KEY_DELETED_BUNDLED, current).apply()
        }
    }

    fun getDeletedBundledArchiveIds(context: Context): Set<String> {
        val prefs = context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        return prefs.getStringSet(KEY_DELETED_BUNDLED, emptySet()).orEmpty()
    }

    /**
     * Deletes all app-owned copies of `<archiveId>.zim` (plus `.zim.idx` and `.zim.part`) across
     * both `filesDir` and `getExternalFilesDirs(null)` so deleted packs never resurrect from
     * duplicate shadow copies.
     */
    fun deleteAllAppOwnedCopies(context: Context, archiveId: String, registeredPath: String? = null): Int {
        val appCtx = context.applicationContext
        val targetStem = archiveId.trim().removeSuffix(".zim").removeSuffix(".ZIM").lowercase(Locale.US)
        if (targetStem.isEmpty()) return 0

        val allowedRoots = buildList {
            add(appCtx.filesDir.canonicalFile)
            runCatching { appCtx.getExternalFilesDirs(null) }.getOrNull()
                ?.filterNotNull()
                ?.forEach { add(it.canonicalFile) }
        }
        fun isAppOwned(file: File): Boolean {
            val canon = runCatching { file.canonicalFile }.getOrNull() ?: return false
            return allowedRoots.any { root -> canon.path.startsWith(root.path + File.separator) }
        }

        val toDelete = linkedSetOf<File>()
        if (!registeredPath.isNullOrBlank()) {
            val reg = File(registeredPath)
            if (isAppOwned(reg)) {
                toDelete.add(reg)
                toDelete.add(File("${reg.absolutePath}.idx"))
                toDelete.add(File("${reg.absolutePath}.part"))
            }
        }

        val scanDirs = buildList {
            add(File(appCtx.filesDir, "zims"))
            add(File(appCtx.filesDir, "terrazim/missions"))
            runCatching { appCtx.getExternalFilesDirs(null) }.getOrNull()
                ?.filterNotNull()
                ?.forEach { root ->
                    add(File(root, "zims"))
                    add(File(root, "terrazim/missions"))
                }
        }

        for (dir in scanDirs) {
            if (!dir.isDirectory) continue
            val files = dir.listFiles() ?: continue
            for (f in files) {
                if (!f.isFile || !isAppOwned(f)) continue
                val lower = f.name.lowercase(Locale.US)
                if (lower == "$targetStem.zim" ||
                    lower == "$targetStem.zim.idx" ||
                    lower == "$targetStem.zim.part"
                ) {
                    toDelete.add(f)
                }
            }
        }

        var deletedCount = 0
        for (f in toDelete) {
            if (f.isFile && runCatching { f.delete() }.getOrDefault(false)) {
                deletedCount += 1
            }
        }
        markBundledArchiveDeleted(appCtx, targetStem)
        return deletedCount
    }

    data class PairedZimEntry(
        val zimFilename: String,
        val idxFilename: String?,
        val isPrivate: Boolean
    )

    data class SafDirectoryRecord(
        val treeUri: String,
        val displayName: String,
        val zimCount: Int,
        val idxCount: Int,
        val isFat32: Boolean,
        val storageOrigin: String,
        val addedAtIso: String
    ) {
        fun toJSObject(): JSObject = JSObject()
            .put("treeUri", treeUri)
            .put("displayName", displayName)
            .put("zimCount", zimCount)
            .put("idxCount", idxCount)
            .put("isFat32", isFat32)
            .put("storageOrigin", storageOrigin)
            .put("addedAtIso", addedAtIso)
    }

    data class SafMountResult(
        val directory: SafDirectoryRecord,
        val registeredCount: Int,
        val isFat32: Boolean,
        val warning: String?
    )

    // Tracks registered archiveIds belonging to each mounted SAF tree URI so removal unregisters cleanly.
    private val mountedArchivesByTree = ConcurrentHashMap<String, MutableSet<String>>()

    fun isPersonalTracksFilename(filename: String): Boolean {
        val base = filename.substringAfterLast('/').substringAfterLast('\\').trim().lowercase(Locale.US)
        return base.startsWith("personal_tracks")
    }

    /**
     * Filters `*.zim` filenames and pairs matching companion `*.zim.idx` files by exact stem.
     * Excludes `personal_tracks*` archives when `includePrivate` is false (default for catalogs/sharing).
     */
    fun filterAndPairZimEntries(
        filenames: List<String>,
        includePrivate: Boolean = false
    ): List<PairedZimEntry> {
        val normalized = filenames.map { it.trim() }.filter { it.isNotEmpty() }
        val idxByLower = mutableMapOf<String, String>()
        for (name in normalized) {
            if (name.lowercase(Locale.US).endsWith(".zim.idx")) {
                idxByLower[name.lowercase(Locale.US)] = name
            }
        }
        val results = mutableListOf<PairedZimEntry>()
        for (name in normalized) {
            val lower = name.lowercase(Locale.US)
            if (!lower.endsWith(".zim")) continue
            val isPrivate = isPersonalTracksFilename(name)
            if (isPrivate && !includePrivate) continue
            val pairedIdx = idxByLower["$lower.idx"]
            results.add(
                PairedZimEntry(
                    zimFilename = name,
                    idxFilename = pairedIdx,
                    isPrivate = isPrivate
                )
            )
        }
        return results.sortedBy { it.zimFilename.lowercase(Locale.US) }
    }

    /**
     * Returns true when a write/download of `targetSizeBytes` would exceed the FAT32 4 GiB limit.
     */
    fun isFat32FourGibWarningRequired(targetSizeBytes: Long, isFat32Volume: Boolean): Boolean {
        return isFat32Volume && targetSizeBytes >= FAT32_MAX_FILE_BYTES
    }

    /**
     * Inspects `/proc/mounts`-formatted lines to determine whether a storage path or SAF volume ID
     * resides on a FAT32 (`vfat` / `msdos` / `fat32`) filesystem.
     */
    fun detectFat32FromMountsText(mountsContent: String, pathOrVolumeId: String): Boolean {
        val needle = pathOrVolumeId.trim().lowercase(Locale.US)
        if (needle.isEmpty()) return false
        var bestMatchLen = -1
        var bestMatchFat = false
        for (rawLine in mountsContent.lineSequence()) {
            val parts = rawLine.trim().split(Regex("\\s+"))
            if (parts.size < 3) continue
            val mountPoint = parts[1].lowercase(Locale.US)
            val fsType = parts[2].lowercase(Locale.US)
            val matches = needle == mountPoint ||
                needle.startsWith("$mountPoint/") ||
                mountPoint.endsWith("/$needle") ||
                mountPoint.contains("/$needle/")
            if (matches && mountPoint.length > bestMatchLen) {
                bestMatchLen = mountPoint.length
                bestMatchFat = fsType == "vfat" || fsType == "msdos" || fsType == "fat32"
            }
        }
        return bestMatchFat
    }

    fun isPathOnFat32(pathOrVolumeId: String): Boolean {
        return runCatching {
            val mounts = File("/proc/mounts")
            if (!mounts.isFile) return false
            detectFat32FromMountsText(mounts.readText(), pathOrVolumeId)
        }.getOrDefault(false)
    }

    fun buildOpenDocumentTreeIntent(): Intent {
        return Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).apply {
            addFlags(
                Intent.FLAG_GRANT_READ_URI_PERMISSION or
                    Intent.FLAG_GRANT_WRITE_URI_PERMISSION or
                    Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION or
                    Intent.FLAG_GRANT_PREFIX_URI_PERMISSION
            )
        }
    }

    fun persistAndMountTree(
        context: Context,
        treeUri: Uri,
        bridge: NoSignalMeshBridge = NoSignalMeshBridge
    ): SafMountResult {
        val appCtx = context.applicationContext
        val flags = Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
        runCatching {
            appCtx.contentResolver.takePersistableUriPermission(treeUri, flags)
        }.onFailure {
            runCatching {
                appCtx.contentResolver.takePersistableUriPermission(
                    treeUri,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION
                )
            }
        }

        val rootDoc = DocumentFile.fromTreeUri(appCtx, treeUri)
        val displayName = rootDoc?.name?.takeIf { it.isNotBlank() }
            ?: treeUri.lastPathSegment?.substringAfterLast(':')
            ?: "External Map Folder"

        val volumeHint = extractVolumeIdFromTreeUri(treeUri.toString())
        val isFat32 = volumeHint != null && isPathOnFat32(volumeHint)

        val (registeredCount, idxCount) = mountDocumentTree(appCtx, treeUri, rootDoc, bridge)
        val nowIso = isoNowUtc()

        val record = SafDirectoryRecord(
            treeUri = treeUri.toString(),
            displayName = displayName,
            zimCount = registeredCount,
            idxCount = idxCount,
            isFat32 = isFat32,
            storageOrigin = "microsd_saf",
            addedAtIso = nowIso
        )
        upsertPersistedDirectory(appCtx, record)

        val warning = if (isFat32) {
            "Selected microSD/USB volume appears to use FAT32 (4 GiB single-file limit). Format as exFAT for full-state or CONUS .zim archives > 4 GB."
        } else {
            null
        }
        return SafMountResult(
            directory = record,
            registeredCount = registeredCount,
            isFat32 = isFat32,
            warning = warning
        )
    }

    fun listPersistedDirectories(context: Context): List<SafDirectoryRecord> {
        val prefs = context.applicationContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val raw = prefs.getString(KEY_DIRS_JSON, null) ?: return emptyList()
        return runCatching {
            val arr = JSONArray(raw)
            val list = mutableListOf<SafDirectoryRecord>()
            for (i in 0 until arr.length()) {
                val o = arr.optJSONObject(i) ?: continue
                list.add(
                    SafDirectoryRecord(
                        treeUri = o.optString("treeUri"),
                        displayName = o.optString("displayName", "Map Folder"),
                        zimCount = o.optInt("zimCount", 0),
                        idxCount = o.optInt("idxCount", 0),
                        isFat32 = o.optBoolean("isFat32", false),
                        storageOrigin = o.optString("storageOrigin", "microsd_saf"),
                        addedAtIso = o.optString("addedAtIso", "")
                    )
                )
            }
            list.filter { it.treeUri.isNotBlank() }
        }.getOrDefault(emptyList())
    }

    fun removePersistedDirectory(
        context: Context,
        treeUriString: String,
        bridge: NoSignalMeshBridge = NoSignalMeshBridge
    ): Pair<Boolean, Int> {
        val appCtx = context.applicationContext
        val existing = listPersistedDirectories(appCtx)
        val remaining = existing.filterNot { it.treeUri == treeUriString }
        val existed = remaining.size != existing.size
        savePersistedDirectories(appCtx, remaining)

        var unregistered = 0
        val archiveIds = mountedArchivesByTree.remove(treeUriString).orEmpty()
        for (aid in archiveIds) {
            if (bridge.unregisterZim(aid)) {
                unregistered += 1
            }
        }

        runCatching {
            val uri = Uri.parse(treeUriString)
            appCtx.contentResolver.releasePersistableUriPermission(
                uri,
                Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
            )
        }
        return existed to unregistered
    }

    /**
     * First-boot auto-provisioning for `.zim` archives bundled inside `assets/bundled_zims/`
     * (used by the `withWorldBasemap` APK flavor so `nosignal_basemap_world.zim` or legacy
     * `openmapzim_world_base.zim` works out of the box with zero `adb push` or external network calls).
     *
     * Idempotent and thread-safe: never overwrites an existing non-empty copy in `filesDir/zims/`
     * or any external `files/zims/` directory, cleans up partial `.tmp` leftovers, size-checks
     * the streamed copy, and atomically renames `<name>.tmp` -> `<name>`.
     */
    fun provisionBundledAssets(
        context: Context,
        internalZimsDir: File = File(context.applicationContext.filesDir, "zims"),
        externalZimsDirs: List<File> = runCatching {
            context.applicationContext.getExternalFilesDirs(null)
                ?.filterNotNull()
                ?.map { File(it, "zims") }
                ?: emptyList()
        }.getOrDefault(emptyList())
    ): Int {
        val assets = context.applicationContext.assets
        val assetNames = runCatching { assets.list(BUNDLED_ZIMS_ASSET_DIR)?.toList() }
            .getOrNull()
            ?: return 0
        if (assetNames.isEmpty()) return 0

        val deletedBundled = getDeletedBundledArchiveIds(context)
        val filteredAssets = assetNames.filterNot { name ->
            name.removeSuffix(".zim").removeSuffix(".ZIM").lowercase(Locale.US) in deletedBundled
        }
        if (filteredAssets.isEmpty()) return 0

        return provisionBundledAssets(
            assetNames = filteredAssets,
            internalZimsDir = internalZimsDir,
            externalZimsDirs = externalZimsDirs,
            openAsset = { name -> assets.open("$BUNDLED_ZIMS_ASSET_DIR/$name") },
            expectedAssetSize = { name ->
                runCatching {
                    assets.openFd("$BUNDLED_ZIMS_ASSET_DIR/$name").use { afd ->
                        afd.length.takeIf { it > 0L }
                    }
                }.getOrNull()
            }
        )
    }

    internal fun provisionBundledAssets(
        assetNames: List<String>,
        internalZimsDir: File,
        externalZimsDirs: List<File> = emptyList(),
        openAsset: (String) -> InputStream,
        expectedAssetSize: (String) -> Long? = { null }
    ): Int {
        val bundledZims = assetNames
            .map { it.trim() }
            .filter { name ->
                name.isNotEmpty() &&
                    name.lowercase(Locale.US).endsWith(".zim") &&
                    !name.contains('/') &&
                    !name.contains('\\') &&
                    !name.contains("..")
            }
            .sortedBy { it.lowercase(Locale.US) }

        if (bundledZims.isEmpty()) return 0

        synchronized(bundledProvisionLock) {
            runCatching { internalZimsDir.mkdirs() }
            val existingSearchDirs = listOf(internalZimsDir) + externalZimsDirs
            var provisionedCount = 0

            for (assetName in bundledZims) {
                val targetFile = File(internalZimsDir, assetName)
                val tmpFile = File(internalZimsDir, "$assetName.tmp")

                val existingCopy = existingSearchDirs
                    .map { File(it, assetName) }
                    .firstOrNull { it.isFile && it.length() > 0L }
                if (existingCopy != null) {
                    if (tmpFile.exists()) {
                        runCatching { tmpFile.delete() }
                    }
                    continue
                }

                if (tmpFile.exists()) {
                    runCatching { tmpFile.delete() }
                }

                val expectedSize = runCatching { expectedAssetSize(assetName) }
                    .getOrNull()
                    ?.takeIf { it > 0L }

                val provisioned = runCatching {
                    var bytesWritten = 0L
                    openAsset(assetName).use { input ->
                        FileOutputStream(tmpFile).use { output ->
                            val buffer = ByteArray(BUNDLED_COPY_BUFFER_BYTES)
                            while (true) {
                                val read = input.read(buffer)
                                if (read < 0) break
                                if (read > 0) {
                                    output.write(buffer, 0, read)
                                    bytesWritten += read
                                }
                            }
                            output.flush()
                            runCatching { output.fd.sync() }
                        }
                    }

                    val onDiskSize = tmpFile.length()
                    if (bytesWritten <= 0L || onDiskSize != bytesWritten) {
                        throw IllegalStateException(
                            "Size check failed for bundled asset $assetName (written=$bytesWritten, onDisk=$onDiskSize)"
                        )
                    }
                    if (expectedSize != null && bytesWritten != expectedSize) {
                        throw IllegalStateException(
                            "Size mismatch for bundled asset $assetName (written=$bytesWritten, expected=$expectedSize)"
                        )
                    }
                    if (targetFile.exists() && targetFile.length() == 0L) {
                        targetFile.delete()
                    }
                    if (!tmpFile.renameTo(targetFile)) {
                        throw IllegalStateException(
                            "Atomic rename failed for bundled asset ${tmpFile.absolutePath} -> ${targetFile.absolutePath}"
                        )
                    }
                    Log.i(
                        TAG,
                        "Provisioned bundled ZIM asset $assetName ($bytesWritten B) -> ${targetFile.absolutePath}"
                    )
                    true
                }.onFailure { err ->
                    runCatching { tmpFile.delete() }
                    Log.w(TAG, "Failed to provision bundled ZIM asset $assetName: ${err.message}")
                }.getOrDefault(false)

                if (provisioned) {
                    provisionedCount += 1
                }
            }

            return provisionedCount
        }
    }

    /**
     * Auto-scans internal app storage (`filesDir/zims`, `filesDir/terrazim/missions`),
     * app-private external/microSD storage (`getExternalFilesDirs(null)[i]/zims`),
     * and any previously persisted SAF directories.
     */
    fun autoScanLocalAndMicroSdDirs(
        context: Context,
        bridge: NoSignalMeshBridge = NoSignalMeshBridge
    ): Int {
        val appCtx = context.applicationContext
        var registeredTotal = 0

        val internalZimsDir = File(appCtx.filesDir, "zims").also { runCatching { it.mkdirs() } }
        val externalZimsDirs = mutableListOf<File>()
        val candidateDirs = mutableListOf<Triple<File, String, Boolean>>()

        val externalRoots = runCatching { appCtx.getExternalFilesDirs(null) }.getOrNull()
        externalRoots?.forEachIndexed { idx, root ->
            if (root != null) {
                val origin = if (idx == 0) "internal" else "microsd_app"
                // Ensure the app owns `Android/data/<pkg>/files/zims/` so Android 15 FUSE allows
                // both the app UID and USB/adb drop (`ext_data_rw`) to read/write out of the box.
                val extZimsDir = File(root, "zims").also { runCatching { it.mkdirs() } }
                externalZimsDirs.add(extZimsDir)
                candidateDirs.add(Triple(extZimsDir, origin, true))
                candidateDirs.add(Triple(File(root, "terrazim/missions"), origin, true))
            }
        }

        // Internal app-private directories are scanned after external directories so user-downloaded
        // or USB-copied files in `/sdcard/Android/data/.../files/zims/` always win over bundled copies.
        candidateDirs.add(Triple(internalZimsDir, "internal", false))
        candidateDirs.add(Triple(File(appCtx.filesDir, "terrazim/missions"), "internal", false))

        // First-boot auto-provisioning for any APK-bundled `.zim` assets (e.g. `nosignal_basemap_world.zim` / `openmapzim_world_base.zim`).
        provisionBundledAssets(
            context = appCtx,
            internalZimsDir = internalZimsDir,
            externalZimsDirs = externalZimsDirs
        )

        val discoveredCandidates = mutableListOf<CandidateZimFile>()
        for ((dir, origin, isExternal) in candidateDirs) {
            if (!dir.exists() || !dir.isDirectory) continue
            val files = dir.listFiles()?.filter { it.isFile && it.length() > 0L } ?: continue
            val byName = files.associateBy { it.name }
            val paired = filterAndPairZimEntries(files.map { it.name }, includePrivate = true)
            for (entry in paired) {
                val zimFile = byName[entry.zimFilename] ?: continue
                val idxFile = entry.idxFilename?.let { byName[it] }
                discoveredCandidates.add(
                    CandidateZimFile(
                        file = zimFile,
                        idxFile = idxFile,
                        storageOrigin = origin,
                        isExternal = isExternal
                    )
                )
            }
        }

        val preferredCandidates = selectPreferredZimCandidates(discoveredCandidates)
        val existingIds = runCatching {
            bridge.listRegisteredZims(appCtx).map { it.archiveId }.toMutableSet()
        }.getOrDefault(mutableSetOf())

        for (cand in preferredCandidates) {
            val expectedId = cand.archiveId
            val currentlyRegisteredPath = bridge.getRegisteredPath(expectedId)
            if (expectedId in existingIds &&
                currentlyRegisteredPath != null &&
                File(currentlyRegisteredPath).absolutePath == cand.file.absolutePath
            ) {
                continue
            }
            if (expectedId in existingIds &&
                currentlyRegisteredPath != null &&
                File(currentlyRegisteredPath).absolutePath != cand.file.absolutePath
            ) {
                Log.i(
                    TAG,
                    "Replacing shadowed archive '$expectedId': $currentlyRegisteredPath -> ${cand.file.absolutePath}"
                )
                runCatching { bridge.unregisterZim(expectedId) }
                existingIds.remove(expectedId)
            }
            runCatching {
                val summary = bridge.registerZimPath(
                    context = appCtx,
                    path = cand.file.absolutePath,
                    idxPath = cand.idxFile?.absolutePath,
                    storageOrigin = cand.storageOrigin
                )
                existingIds.add(summary.archiveId)
                registeredTotal += 1
            }.onFailure { err ->
                Log.w(TAG, "Failed to register ${cand.file.absolutePath}: ${err.message}")
            }
        }

        // Re-mount persisted SAF trees (zero-copy via POSIX RawFd)
        for (dir in listPersistedDirectories(appCtx)) {
            runCatching {
                val uri = Uri.parse(dir.treeUri)
                val rootDoc = DocumentFile.fromTreeUri(appCtx, uri)
                if (rootDoc != null && rootDoc.exists()) {
                    val (count, _) = mountDocumentTree(appCtx, uri, rootDoc, bridge, existingIds)
                    registeredTotal += count
                }
            }.onFailure { err ->
                Log.w(TAG, "Failed to remount SAF tree ${dir.treeUri}: ${err.message}")
            }
        }
        return registeredTotal
    }

    private fun mountDocumentTree(
        context: Context,
        treeUri: Uri,
        rootDoc: DocumentFile?,
        bridge: NoSignalMeshBridge,
        alreadyRegisteredIds: MutableSet<String> = mutableSetOf()
    ): Pair<Int, Int> {
        if (rootDoc == null || !rootDoc.isDirectory) return 0 to 0
        val allDocs = mutableListOf<DocumentFile>()
        collectDocuments(rootDoc, allDocs, 0)

        val docsByName = mutableMapOf<String, DocumentFile>()
        for (doc in allDocs) {
            val name = doc.name ?: continue
            docsByName[name] = doc
        }

        val paired = filterAndPairZimEntries(docsByName.keys.toList(), includePrivate = false)
        val trackedIds = mountedArchivesByTree.getOrPut(treeUri.toString()) { mutableSetOf() }
        var registeredCount = 0
        var idxCount = 0

        for (entry in paired) {
            val zimDoc = docsByName[entry.zimFilename] ?: continue
            val stemId = entry.zimFilename.removeSuffix(".zim").removeSuffix(".ZIM")
            if (stemId in alreadyRegisteredIds) {
                if (entry.idxFilename != null) idxCount += 1
                continue
            }
            val idxDoc = entry.idxFilename?.let { docsByName[it] }
            if (idxDoc != null) idxCount += 1

            val pfd = runCatching {
                context.contentResolver.openFileDescriptor(zimDoc.uri, "r")
            }.getOrNull() ?: continue

            val idxPfd = idxDoc?.let {
                runCatching { context.contentResolver.openFileDescriptor(it.uri, "r") }.getOrNull()
            }

            // Transfer POSIX FD ownership strictly into Rust File::from_raw_fd.
            val rawFd = pfd.detachFd()
            val rawIdxFd = idxPfd?.detachFd()
            runCatching {
                val summary = bridge.registerZimFd(
                    context = context,
                    fd = rawFd,
                    filename = entry.zimFilename,
                    idxFd = rawIdxFd,
                    storageOrigin = "microsd_saf"
                )
                trackedIds.add(summary.archiveId)
                alreadyRegisteredIds.add(summary.archiveId)
                registeredCount += 1
            }.onFailure { err ->
                Log.w(TAG, "registerZimFd failed for ${entry.zimFilename}: ${err.message}")
            }
        }
        return registeredCount to idxCount
    }

    private fun collectDocuments(dir: DocumentFile, out: MutableList<DocumentFile>, depth: Int) {
        if (depth > MAX_SCAN_DEPTH) return
        val children = runCatching { dir.listFiles() }.getOrNull() ?: return
        for (child in children) {
            if (child.isDirectory) {
                collectDocuments(child, out, depth + 1)
            } else if (child.isFile) {
                val name = child.name?.lowercase(Locale.US) ?: continue
                if (name.endsWith(".zim") || name.endsWith(".zim.idx")) {
                    out.add(child)
                }
            }
        }
    }

    private fun extractVolumeIdFromTreeUri(treeUri: String): String? {
        val decoded = Uri.decode(treeUri)
        val idx = decoded.indexOf("/tree/")
        if (idx < 0) return null
        val tail = decoded.substring(idx + 6)
        val vol = tail.substringBefore(':').trim()
        return vol.takeIf { it.isNotEmpty() && !it.equals("primary", ignoreCase = true) }
    }

    private fun upsertPersistedDirectory(context: Context, record: SafDirectoryRecord) {
        val list = listPersistedDirectories(context).filterNot { it.treeUri == record.treeUri }.toMutableList()
        list.add(record)
        savePersistedDirectories(context, list)
    }

    private fun savePersistedDirectories(context: Context, list: List<SafDirectoryRecord>) {
        val arr = JSONArray()
        for (item in list) {
            arr.put(
                JSONObject()
                    .put("treeUri", item.treeUri)
                    .put("displayName", item.displayName)
                    .put("zimCount", item.zimCount)
                    .put("idxCount", item.idxCount)
                    .put("isFat32", item.isFat32)
                    .put("storageOrigin", item.storageOrigin)
                    .put("addedAtIso", item.addedAtIso)
            )
        }
        context.applicationContext
            .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .edit()
            .putString(KEY_DIRS_JSON, arr.toString())
            .apply()
    }

    private fun isoNowUtc(): String {
        val fmt = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US)
        fmt.timeZone = TimeZone.getTimeZone("UTC")
        return fmt.format(Date())
    }
}
