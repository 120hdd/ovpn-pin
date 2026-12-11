package com.erelay.relay

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import relay.Relay

/**
 * Keeps Multi connection's ports open with the window closed.
 *
 * The ports themselves are the Go core's, in this process; this service does
 * nothing but hold the process in the foreground, with a notification that
 * says how many are open and a button that closes them all. Started when the
 * first port opens and stopped when the last one closes ([keep]).
 */
class PortsService : Service() {

    companion object {
        private const val CHANNEL = "relay.ports"
        private const val NOTIFICATION = 2
        private const val ACTION_STOP_ALL = "com.erelay.relay.PORTS_STOP_ALL"
        private const val EXTRA_COUNT = "count"

        @Volatile private var running = false

        /** Brings the service up for [open] ports, or down when there are none. */
        fun keep(ctx: Context, open: Int) {
            if (open > 0) {
                try {
                    ContextCompat.startForegroundService(ctx,
                        Intent(ctx, PortsService::class.java).putExtra(EXTRA_COUNT, open))
                } catch (e: Exception) {
                    // Android 12+ refuses a foreground start from the
                    // background; the ports still run while the window is
                    // up, and the next open from the window starts it.
                    Log.w(RelayVpnService.TAG, "multi connection service: ${e.message}")
                }
            } else if (running) {
                ctx.stopService(Intent(ctx, PortsService::class.java))
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP_ALL) {
            try { Relay.stopAllPortProxies() } catch (e: Exception) { }
            running = false
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        val count = intent?.getIntExtra(EXTRA_COUNT, 1) ?: 1
        val type = if (Build.VERSION.SDK_INT >= 34) ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE else 0
        ServiceCompat.startForeground(this, NOTIFICATION, notification(count), type)
        running = true
        // Not restarted by Android after being killed: the ports died with
        // the process, and a notification for ports that are not open lies.
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        running = false
        super.onDestroy()
    }

    private fun notification(count: Int): android.app.Notification {
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL, "Multi connection", NotificationManager.IMPORTANCE_LOW))
        }
        val open = PendingIntent.getActivity(this, 10,
            Intent(this, MainActivity::class.java).putExtra(MainActivity.EXTRA_HOME, true)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 11,
            Intent(this, PortsService::class.java).setAction(ACTION_STOP_ALL),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        return NotificationCompat.Builder(this, CHANNEL)
            .setContentTitle(if (count == 1) "1 port open" else "$count ports open")
            .setContentText("Multi connection: each port goes out by its own server.")
            .setSmallIcon(R.drawable.ic_relay)
            .setContentIntent(open)
            .addAction(0, "Close all", stop)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .build()
    }
}
