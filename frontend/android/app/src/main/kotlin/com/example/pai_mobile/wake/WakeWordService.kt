package com.example.pai_mobile.wake

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import io.flutter.plugin.common.MethodChannel

/**
 * Keeps PAI allowed to use the microphone while the app is in the background, so the wake word can be heard (the detector
 * itself runs in the Flutter engine, which this process keeps alive). It records nothing: it only owns the persistent
 * notification Android requires for background microphone use, and shows what the voice turn is doing.
 *
 * Android only lets a microphone foreground service START while the app is visible, so Flutter starts it when the user turns
 * the wake word on (or opens the app with it on); it then keeps running until the user switches the wake word off, taps
 * "Turn off" on the notification, or removes the app.
 */
class WakeWordService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_TURN_OFF -> {
                // The notification's button: tell Flutter (it clears the user's setting) and stop.
                WakeBridge.channel?.invokeMethod("turnedOff", null)
                stopForeground(STOP_FOREGROUND_REMOVE)
                running = false
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_UPDATE -> if (running) notify(intent.getStringExtra(EXTRA_TEXT) ?: DEFAULT_TEXT)
            else -> {
                val n = build(intent?.getStringExtra(EXTRA_TEXT) ?: DEFAULT_TEXT)
                try {
                    if (Build.VERSION.SDK_INT >= 29) startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
                    else startForeground(NOTIFICATION_ID, n)
                    running = true
                } catch (e: Exception) {
                    // Android refused (for example the app is not visible): Flutter is told through the channel result of start().
                    running = false
                    stopSelf()
                }
            }
        }
        return START_NOT_STICKY            // never restarted by the system on its own: the user chose when it runs
    }

    override fun onDestroy() {
        running = false
        super.onDestroy()
    }

    private fun build(text: String): Notification {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL_ID) == null) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "Wake word", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shown while PAI listens for your wake word"
                    setShowBadge(false)
                }
            )
        }
        val open = packageManager.getLaunchIntentForPackage(packageName)?.let {
            PendingIntent.getActivity(this, 0, it, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        }
        val off = PendingIntent.getService(
            this, 1, Intent(this, WakeWordService::class.java).setAction(ACTION_TURN_OFF),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        // The framework builder (no androidx dependency needed).
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL_ID) else Notification.Builder(this)
        @Suppress("DEPRECATION")
        return builder
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("PAI")
            .setContentText(text)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setCategory(Notification.CATEGORY_SERVICE)
            .setContentIntent(open)
            .addAction(0, "Turn off", off)
            .build()
    }

    private fun notify(text: String) {
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIFICATION_ID, build(text))
    }

    companion object {
        const val CHANNEL = "pai/wake_service"
        private const val CHANNEL_ID = "pai_wake"
        private const val NOTIFICATION_ID = 7421
        private const val ACTION_UPDATE = "com.example.pai_mobile.wake.UPDATE"
        private const val ACTION_TURN_OFF = "com.example.pai_mobile.wake.TURN_OFF"
        private const val EXTRA_TEXT = "text"
        private const val DEFAULT_TEXT = "Listening for your wake word"

        @Volatile var running = false
            private set

        fun start(ctx: Context, text: String) {
            val i = Intent(ctx, WakeWordService::class.java).putExtra(EXTRA_TEXT, text)
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
        }

        fun update(ctx: Context, text: String) {
            if (!running) return
            ctx.startService(Intent(ctx, WakeWordService::class.java).setAction(ACTION_UPDATE).putExtra(EXTRA_TEXT, text))
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, WakeWordService::class.java))
            running = false
        }
    }
}

/** The service -> Flutter direction (only used while the Flutter engine is alive). */
object WakeBridge {
    @Volatile var channel: MethodChannel? = null
}
