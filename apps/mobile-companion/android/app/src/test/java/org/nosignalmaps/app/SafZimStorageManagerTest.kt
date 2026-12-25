package org.nosignalmaps.app

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayInputStream
import java.io.File
import java.util.concurrent.atomic.AtomicInteger

/**
 * AND-11: Verifies SafZimStorageManager `.zim` / `.zim.idx` stem pairing, private track
 * exclusion (`personal_tracks*`), FAT32 4 GiB guardrail, and transfer filename safety.
 */
class SafZimStorageManagerTest {

    @get:Rule
    val tempFolder = TemporaryFolder()

    @Test
    fun filtersZimsPairsIdxByStemAndExcludesPersonalTracks() {
        val files = listOf(
            "terrazim_us-ca-yosemite.zim",
            "terrazim_us-ca-yosemite.zim.idx",
            "nosignal_ui_ham.zim",
            "personal_tracks.zim",
            "Personal_Tracks_2026.zim",
            "Personal_Tracks_2026.zim.idx",
            "notes.txt",
            "orphan.zim.idx"
        )

        val shareable = SafZimStorageManager.filterAndPairZimEntries(files, includePrivate = false)
        assertEquals(2, shareable.size)
        assertEquals("nosignal_ui_ham.zim", shareable[0].zimFilename)
        assertNull(shareable[0].idxFilename)
        assertFalse(shareable[0].isPrivate)

        assertEquals("terrazim_us-ca-yosemite.zim", shareable[1].zimFilename)
        assertEquals("terrazim_us-ca-yosemite.zim.idx", shareable[1].idxFilename)
        assertFalse(shareable[1].isPrivate)

        val allEntries = SafZimStorageManager.filterAndPairZimEntries(files, includePrivate = true)
        assertEquals(4, allEntries.size)
        val privates = allEntries.filter { it.isPrivate }.map { it.zimFilename }.toSet()
        assertEquals(setOf("personal_tracks.zim", "Personal_Tracks_2026.zim"), privates)
    }

    @Test
    fun detectsFat32FourGibLimitAndMountsTable() {
        assertTrue(
            SafZimStorageManager.isFat32FourGibWarningRequired(
                targetSizeBytes = SafZimStorageManager.FAT32_MAX_FILE_BYTES,
                isFat32Volume = true
            )
        )
        assertTrue(
            SafZimStorageManager.isFat32FourGibWarningRequired(
                targetSizeBytes = 5_000_000_000L,
                isFat32Volume = true
            )
        )
        assertFalse(
            SafZimStorageManager.isFat32FourGibWarningRequired(
                targetSizeBytes = 1_000_000_000L,
                isFat32Volume = true
            )
        )
        assertFalse(
            SafZimStorageManager.isFat32FourGibWarningRequired(
                targetSizeBytes = 34_880_000_000L,
                isFat32Volume = false
            )
        )

        val sampleMounts = """
            /dev/block/dm-0 / ext4 ro,seclabel 0 0
            /dev/block/vold/public:179,65 /mnt/media_rw/ABCD-1234 vfat rw,dirsync 0 0
            /dev/block/vold/public:179,66 /mnt/media_rw/EXFAT-9999 exfat rw 0 0
        """.trimIndent()
        assertTrue(SafZimStorageManager.detectFat32FromMountsText(sampleMounts, "ABCD-1234"))
        assertFalse(SafZimStorageManager.detectFat32FromMountsText(sampleMounts, "EXFAT-9999"))
    }

    @Test
    fun receiverBlocksPersonalTracksPathTraversalAndRawZip() {
        assertEquals(
            "terrazim_zion.zim",
            NoSignalDropReceiver.validateNativeTransferFilename("terrazim_zion.zim")
        )
        assertEquals(
            "terrazim_zion.zim.idx",
            NoSignalDropReceiver.validateNativeTransferFilename("terrazim_zion.zim.idx")
        )

        val blocked = listOf(
            "personal_tracks.zim",
            "PERSONAL_TRACKS_field.zim",
            "../evil.zim",
            "sub/dir.zim",
            "mission.zip"
        )
        for (bad in blocked) {
            var threw = false
            try {
                NoSignalDropReceiver.validateNativeTransferFilename(bad)
            } catch (_: SecurityException) {
                threw = true
            }
            assertTrue("Expected SecurityException for $bad", threw)
        }
    }

    @Test
    fun provisionBundledAssetsCopiesAtomicallyIsIdempotentAndPreservesUserCopy() {
        val internalDir = tempFolder.newFolder("internal_zims")
        val externalDir = tempFolder.newFolder("external_zims")
        val payload = byteArrayOf('Z'.code.toByte(), 'I'.code.toByte(), 'M'.code.toByte(), 4, 6, 0, 3, 0) +
            ByteArray(1024) { (it % 251).toByte() }
        val openCalls = AtomicInteger(0)

        // Seed an older partial .tmp file to verify recovery/cleanup on first boot.
        val staleTmp = File(internalDir, "openmapzim_world_base.zim.tmp")
        staleTmp.writeBytes(byteArrayOf(1, 2, 3))

        val firstCount = SafZimStorageManager.provisionBundledAssets(
            assetNames = listOf("openmapzim_world_base.zim", "README.txt", "../escape.zim"),
            internalZimsDir = internalDir,
            externalZimsDirs = listOf(externalDir),
            openAsset = { name ->
                assertEquals("openmapzim_world_base.zim", name)
                openCalls.incrementAndGet()
                ByteArrayInputStream(payload)
            },
            expectedAssetSize = { payload.size.toLong() }
        )

        assertEquals(1, firstCount)
        assertEquals(1, openCalls.get())
        val provisioned = File(internalDir, "openmapzim_world_base.zim")
        assertTrue(provisioned.isFile)
        assertArrayEquals(payload, provisioned.readBytes())
        assertFalse("Temporary file must be atomically renamed away", staleTmp.exists())

        // Simulate user updating the file on disk; second boot must be a strict no-op.
        val userUpdatedPayload = byteArrayOf('Z'.code.toByte(), 'I'.code.toByte(), 'M'.code.toByte(), 4, 9, 9, 9, 9)
        provisioned.writeBytes(userUpdatedPayload)

        val secondCount = SafZimStorageManager.provisionBundledAssets(
            assetNames = listOf("openmapzim_world_base.zim"),
            internalZimsDir = internalDir,
            externalZimsDirs = listOf(externalDir),
            openAsset = {
                openCalls.incrementAndGet()
                ByteArrayInputStream(payload)
            },
            expectedAssetSize = { payload.size.toLong() }
        )

        assertEquals(0, secondCount)
        assertEquals(1, openCalls.get())
        assertArrayEquals(userUpdatedPayload, provisioned.readBytes())
    }

    @Test
    fun provisionBundledAssetsSkipsWhenExternalCopyExistsAndRejectsSizeMismatch() {
        val internalDir = tempFolder.newFolder("internal_zims_2")
        val externalDir = tempFolder.newFolder("external_zims_2")
        val externalCopy = File(externalDir, "openmapzim_world_base.zim")
        val externalBytes = byteArrayOf('Z'.code.toByte(), 'I'.code.toByte(), 'M'.code.toByte(), 4, 42, 43)
        externalCopy.writeBytes(externalBytes)

        val openCalls = AtomicInteger(0)
        val skippedCount = SafZimStorageManager.provisionBundledAssets(
            assetNames = listOf("openmapzim_world_base.zim"),
            internalZimsDir = internalDir,
            externalZimsDirs = listOf(externalDir),
            openAsset = {
                openCalls.incrementAndGet()
                ByteArrayInputStream(ByteArray(32))
            },
            expectedAssetSize = { 32L }
        )
        assertEquals(0, skippedCount)
        assertEquals(0, openCalls.get())
        assertFalse(File(internalDir, "openmapzim_world_base.zim").exists())
        assertArrayEquals(externalBytes, externalCopy.readBytes())

        // Size mismatch must fail cleanly without leaving partial target or .tmp file behind.
        val failedCount = SafZimStorageManager.provisionBundledAssets(
            assetNames = listOf("truncated_world.zim"),
            internalZimsDir = internalDir,
            externalZimsDirs = emptyList(),
            openAsset = { ByteArrayInputStream(ByteArray(16)) },
            expectedAssetSize = { 64L }
        )
        assertEquals(0, failedCount)
        assertFalse(File(internalDir, "truncated_world.zim").exists())
        assertFalse(File(internalDir, "truncated_world.zim.tmp").exists())
    }
}
