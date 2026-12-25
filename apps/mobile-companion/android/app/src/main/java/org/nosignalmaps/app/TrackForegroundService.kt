package org.nosignalmaps.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import androidx.core.app.NotificationCompat
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong

/**
 * Location foreground service recording offline GNSS GPX breadcrumbs into
 * `filesDir/tracks/` without modifying immutable `.zim` archives or exposing
 * private tracks to public catalogs / NoSignalDrop.
 */
class TrackForegroundService : Service(), LocationListener {
    private var locationManager: LocationManager? = null
    private var gpxFile: File? = null
    private var lastLocation: Location? = null
    private var closed = false

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureNotificationChannel()
        val notification: Notification = NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("NoSignalMaps Track Recording")
            .setContentText("Recording offline GPS track to private local storage")
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setOngoing(true)
            .build()

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIF_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION
                )
            } else {
                startForeground(NOTIF_ID, notification)
            }
        } catch (_: SecurityException) {
            recordingFlag.set(false)
            stopSelf()
            return START_NOT_STICKY
        }

        val rawTrackId = intent?.getStringExtra(EXTRA_TRACK_ID) ?: "track_${System.currentTimeMillis()}"
        val safeTrackId = sanitizeTrackId(rawTrackId)
        val tracksDir = File(filesDir, "tracks").apply { mkdirs() }
        val target = File(tracksDir, "$safeTrackId.gpx")
        if (!target.exists()) {
            target.writeText(
                """<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="NoSignalMaps Android"><trk><name>${escapeXml(safeTrackId)}</name><trkseg>
"""
            )
        }

        gpxFile = target
        lastLocation = null
        closed = false
        activeTrackId = safeTrackId
        lastGpxPath = target.absolutePath
        recordedPointCount.set(0)
        totalDistanceCm.set(0L)
        startedAtElapsedMs.set(SystemClock.elapsedRealtime())
        stoppedDurationSeconds.set(0L)
        recordingFlag.set(true)

        val lm = getSystemService(LOCATION_SERVICE) as? LocationManager
        locationManager = lm
        try {
            // 5s / 10m cadence keeps locked-screen GPS drain <= 5%/hr on Sonim XP10
            val provider = when {
                lm?.isProviderEnabled(LocationManager.GPS_PROVIDER) == true -> LocationManager.GPS_PROVIDER
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
                    lm?.isProviderEnabled(LocationManager.FUSED_PROVIDER) == true -> LocationManager.FUSED_PROVIDER
                lm?.isProviderEnabled(LocationManager.NETWORK_PROVIDER) == true -> LocationManager.NETWORK_PROVIDER
                else -> LocationManager.GPS_PROVIDER
            }
            lm?.getLastKnownLocation(provider)?.let { lastFix ->
                val ageMs = System.currentTimeMillis() - lastFix.time
                if (ageMs in 0..60_000L) {
                    onLocationChanged(lastFix)
                }
            }
            lm?.requestLocationUpdates(provider, 5_000L, 10.0f, this)
        } catch (_: SecurityException) {
            recordingFlag.set(false)
            stopSelf()
        }
        return START_NOT_STICKY
    }

    override fun onLocationChanged(location: Location) {
        val prev = lastLocation
        if (prev != null) {
            val segDistM = prev.distanceTo(location).toDouble()
            if (segDistM.isFinite() && segDistM > 0.0 && segDistM < 50_000.0) {
                totalDistanceCm.addAndGet((segDistM * 100.0).toLong())
            }
        }
        lastLocation = location
        val iso = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
            timeZone = TimeZone.getTimeZone("UTC")
        }.format(Date(if (location.time > 0L) location.time else System.currentTimeMillis()))
        val trkpt = "  <trkpt lat=\"${location.latitude}\" lon=\"${location.longitude}\">" +
            "<ele>${location.altitude}</ele><time>$iso</time></trkpt>\n"
        gpxFile?.appendText(trkpt)
        recordedPointCount.incrementAndGet()
    }

    override fun onDestroy() {
        runCatching { locationManager?.removeUpdates(this) }
        val started = startedAtElapsedMs.get()
        if (started > 0L) {
            stoppedDurationSeconds.set(((SystemClock.elapsedRealtime() - started) / 1000L).coerceAtLeast(0L))
        }
        if (!closed) {
            closed = true
            gpxFile?.let { file ->
                runCatching {
                    if (file.isFile && !file.readText().trimEnd().endsWith("</gpx>")) {
                        file.appendText("</trkseg></trk></gpx>\n")
                    }
                }
            }
        }
        recordingFlag.set(false)
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }

    private fun ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val mgr = getSystemService(NotificationManager::class.java)
            val chan = NotificationChannel(
                CHANNEL_ID,
                "NoSignalMaps Track Recording",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Active while recording offline GPS breadcrumbs."
                setShowBadge(false)
            }
            mgr?.createNotificationChannel(chan)
        }
    }

    companion object {
        const val EXTRA_TRACK_ID = "trackId"
        private const val CHANNEL_ID = "nosignal_tracks"
        private const val NOTIF_ID = 4107

        private val recordingFlag = AtomicBoolean(false)
        private val recordedPointCount = AtomicInteger(0)
        private val totalDistanceCm = AtomicLong(0L)
        private val startedAtElapsedMs = AtomicLong(0L)
        private val stoppedDurationSeconds = AtomicLong(0L)

        @Volatile
        var activeTrackId: String? = null
            private set

        @Volatile
        var lastGpxPath: String? = null
            private set

        fun isRecording(): Boolean = recordingFlag.get()

        fun getPointCount(): Int = recordedPointCount.get()

        fun getDistanceMeters(): Double = totalDistanceCm.get() / 100.0

        fun getDurationSeconds(): Long {
            val started = startedAtElapsedMs.get()
            if (started <= 0L) return stoppedDurationSeconds.get()
            return if (recordingFlag.get()) {
                ((SystemClock.elapsedRealtime() - started) / 1000L).coerceAtLeast(0L)
            } else {
                stoppedDurationSeconds.get()
            }
        }

        fun readGpxXmlSnapshot(file: File): String {
            val raw = file.readText()
            return if (raw.trimEnd().endsWith("</gpx>")) {
                raw
            } else {
                raw + "</trkseg></trk></gpx>\n"
            }
        }

        fun sanitizeTrackId(raw: String): String =
            raw.trim().replace(Regex("[^A-Za-z0-9._-]"), "_").ifEmpty { "track_${System.currentTimeMillis()}" }

        private fun escapeXml(s: String): String =
            s.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace("\"", "&quot;")
                .replace("'", "&apos;")
    }
}
