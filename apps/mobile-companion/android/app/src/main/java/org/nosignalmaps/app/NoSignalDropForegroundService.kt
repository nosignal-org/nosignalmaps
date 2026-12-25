package org.nosignalmaps.app

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import java.util.Locale

/**
 * Connected-device foreground service displayed while a Field Mission Drop (NoSignalDrop)
 * hotspot/seeding session is active.
 *
 * Shows a low-priority persistent notification with active peer count, verified bytes/sec,
 * and a 1-tap **Stop Sharing** action.
 */
class NoSignalDropForegroundService : Service() {

    private var missionName: String = DEFAULT_MISSION_NAME
    private var hotspotSsid: String = ""
    private var peerCount: Int = 0
    private var verifiedBytesPerSec: Long = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        ensureNotificationChannel()

        when (intent?.action) {
            ACTION_STOP -> {
                val reason = intent.getStringExtra(EXTRA_STOP_REASON) ?: "user_stopped"
                stopCallback?.invoke(reason)
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }

            ACTION_UPDATE_STATS -> {
                peerCount = intent.getIntExtra(EXTRA_PEER_COUNT, peerCount).coerceAtLeast(0)
                verifiedBytesPerSec = intent
                    .getLongExtra(EXTRA_VERIFIED_BYTES_PER_SEC, verifiedBytesPerSec)
                    .coerceAtLeast(0L)
                intent.getStringExtra(EXTRA_MISSION_NAME)?.let { if (it.isNotBlank()) missionName = it }
                intent.getStringExtra(EXTRA_SSID)?.let { hotspotSsid = it }
                if (canPostNotifications()) {
                    val nm = getSystemService(NotificationManager::class.java)
                    nm?.notify(NOTIF_ID, buildNotification())
                }
                return START_NOT_STICKY
            }

            else -> {
                missionName = intent?.getStringExtra(EXTRA_MISSION_NAME)
                    ?.takeIf { it.isNotBlank() } ?: DEFAULT_MISSION_NAME
                hotspotSsid = intent?.getStringExtra(EXTRA_SSID).orEmpty()
                peerCount = intent?.getIntExtra(EXTRA_PEER_COUNT, 0)?.coerceAtLeast(0) ?: 0
                verifiedBytesPerSec = intent
                    ?.getLongExtra(EXTRA_VERIFIED_BYTES_PER_SEC, 0L)
                    ?.coerceAtLeast(0L) ?: 0L

                val notification = buildNotification()
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                        startForeground(
                            NOTIF_ID,
                            notification,
                            ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
                        )
                    } else {
                        startForeground(NOTIF_ID, notification)
                    }
                } catch (_: SecurityException) {
                    stopCallback?.invoke("foreground_permission_denied")
                    stopSelf()
                }
                return START_NOT_STICKY
            }
        }
    }

    override fun onDestroy() {
        stopForeground(STOP_FOREGROUND_REMOVE)
        super.onDestroy()
    }

    private fun buildNotification(): Notification {
        val stopIntent = Intent(this, NoSignalDropForegroundService::class.java).apply {
            action = ACTION_STOP
            putExtra(EXTRA_STOP_REASON, "user_stopped_notification")
        }
        val stopPendingIntent = PendingIntent.getService(
            this,
            STOP_REQUEST_CODE,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val peerLabel = if (peerCount == 1) "1 peer" else "$peerCount peers"
        val rateLabel = formatRate(verifiedBytesPerSec)
        val contentText = buildString {
            append("$peerLabel · $rateLabel verified")
            if (hotspotSsid.isNotBlank()) {
                append(" · $hotspotSsid")
            }
        }

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("NoSignalDrop Sharing · $missionName")
            .setContentText(contentText)
            .setSmallIcon(android.R.drawable.stat_sys_upload)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .addAction(
                android.R.drawable.ic_menu_close_clear_cancel,
                "Stop Sharing",
                stopPendingIntent
            )
            .build()
    }

    private fun canPostNotifications(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
        } else {
            true
        }
    }

    private fun ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val mgr = getSystemService(NotificationManager::class.java)
            val chan = NotificationChannel(
                CHANNEL_ID,
                "NoSignalDrop Peer Sharing",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Displays active peer count and verified transfer rate while sharing maps offline."
                setShowBadge(false)
            }
            mgr?.createNotificationChannel(chan)
        }
    }

    companion object {
        const val ACTION_START = "org.nosignalmaps.app.action.DROP_START"
        const val ACTION_UPDATE_STATS = "org.nosignalmaps.app.action.DROP_UPDATE_STATS"
        const val ACTION_STOP = "org.nosignalmaps.app.action.DROP_STOP"

        const val EXTRA_MISSION_NAME = "missionName"
        const val EXTRA_SSID = "ssid"
        const val EXTRA_PEER_COUNT = "peerCount"
        const val EXTRA_VERIFIED_BYTES_PER_SEC = "verifiedBytesPerSec"
        const val EXTRA_STOP_REASON = "stopReason"

        private const val DEFAULT_MISSION_NAME = "Field Drop"
        private const val CHANNEL_ID = "nosignalmaps_drop"
        private const val NOTIF_ID = 4108
        private const val STOP_REQUEST_CODE = 4109

        @Volatile
        private var stopCallback: ((String) -> Unit)? = null

        fun registerStopCallback(callback: ((String) -> Unit)?) {
            stopCallback = callback
        }

        fun start(
            context: Context,
            missionName: String = DEFAULT_MISSION_NAME,
            ssid: String = "",
            peerCount: Int = 0,
            verifiedBytesPerSec: Long = 0L
        ) {
            val intent = Intent(context, NoSignalDropForegroundService::class.java).apply {
                action = ACTION_START
                putExtra(EXTRA_MISSION_NAME, missionName)
                putExtra(EXTRA_SSID, ssid)
                putExtra(EXTRA_PEER_COUNT, peerCount.coerceAtLeast(0))
                putExtra(EXTRA_VERIFIED_BYTES_PER_SEC, verifiedBytesPerSec.coerceAtLeast(0L))
            }
            context.startForegroundService(intent)
        }

        fun updateStats(
            context: Context,
            peerCount: Int,
            verifiedBytesPerSec: Long
        ) {
            val intent = Intent(context, NoSignalDropForegroundService::class.java).apply {
                action = ACTION_UPDATE_STATS
                putExtra(EXTRA_PEER_COUNT, peerCount.coerceAtLeast(0))
                putExtra(EXTRA_VERIFIED_BYTES_PER_SEC, verifiedBytesPerSec.coerceAtLeast(0L))
            }
            runCatching { context.startService(intent) }
        }

        fun stop(context: Context, reason: String = "user_stopped") {
            val intent = Intent(context, NoSignalDropForegroundService::class.java).apply {
                action = ACTION_STOP
                putExtra(EXTRA_STOP_REASON, reason)
            }
            runCatching { context.stopService(intent) }
        }

        fun formatRate(bytesPerSec: Long): String {
            val b = bytesPerSec.coerceAtLeast(0L).toDouble()
            return when {
                b < 1024.0 -> "${b.toLong()} B/s"
                b < 1024.0 * 1024.0 -> String.format(Locale.US, "%.1f KB/s", b / 1024.0)
                b < 1024.0 * 1024.0 * 1024.0 -> String.format(Locale.US, "%.1f MB/s", b / (1024.0 * 1024.0))
                else -> String.format(Locale.US, "%.2f GB/s", b / (1024.0 * 1024.0 * 1024.0))
            }
        }
    }
}
