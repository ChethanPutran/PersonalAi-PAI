package com.example.pai_mobile.voice

import android.annotation.SuppressLint
import android.app.KeyguardManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.IBinder
import android.text.TextUtils
import android.provider.Settings
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.TextView
import io.flutter.plugin.common.MethodChannel
import kotlin.math.abs

/**
 * Keeps a voice call with PAI alive while the app is in the background (PAI-FE-012). The conversation itself runs in the
 * Flutter engine, which this foreground service keeps alive and allowed to use the microphone; the service records
 * nothing. It shows an ongoing notification (what is happening, tap to return, End) and, when the user allowed
 * "Display over other apps", a small draggable call bubble over other apps (tap to return, the cross ends the call) with
 * the newest caption beside it, and the approvals of the call as a pop-up ([VoiceApprovalPopup]).
 *
 * Android only lets a microphone foreground service START while the app is visible, so Flutter starts it when the call
 * begins; it runs until the call ends. Never restarted by the system on its own.
 */
class VoiceCallService : Service() {

    private var bubble: View? = null
    private var bubbleCore: View? = null
    private var phase = "listening"
    private var text = DEFAULT_TEXT
    private var bubbleWanted = false
    private var bubbleAt: WindowManager.LayoutParams? = null
    private var caption: TextView? = null
    private var dragging = false
    private val popup by lazy { VoiceApprovalPopup(this, ::answer, ::openApp) }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_END -> {
                // The notification's or the bubble's End: Flutter ends the call (microphone, socket), then stops us.
                VoiceCallBridge.channel?.invokeMethod("end", null)
                removeBubble()
                hideApproval()
                stopForeground(STOP_FOREGROUND_REMOVE)
                running = false
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_UPDATE -> if (running) {
                text = intent.getStringExtra(EXTRA_TEXT) ?: text
                phase = intent.getStringExtra(EXTRA_PHASE) ?: phase
                notifyNow()
                paintBubble()
            }
            ACTION_SHOW_BUBBLE -> if (running) { bubbleWanted = true; showBubble() }
            ACTION_HIDE_BUBBLE -> { bubbleWanted = false; removeBubble() }
            ACTION_SHOW_APPROVAL -> if (running) showApproval(intent)
            ACTION_HIDE_APPROVAL -> hideApproval()
            else -> {
                text = intent?.getStringExtra(EXTRA_TEXT) ?: DEFAULT_TEXT
                try {
                    val n = build()
                    if (Build.VERSION.SDK_INT >= 29) startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
                    else startForeground(NOTIFICATION_ID, n)
                    running = true
                } catch (e: Exception) {
                    // Android refused (for example the app was not visible): the call still runs while the app is open.
                    running = false
                    stopSelf()
                }
            }
        }
        return START_NOT_STICKY
    }

    override fun onCreate() {
        super.onCreate()
        current = this
    }

    override fun onDestroy() {
        removeBubble()
        hideApproval()
        current = null
        running = false
        super.onDestroy()
    }

    // ------------------------------------------------------------------ notification

    private fun openAppIntent(): Intent? =
        packageManager.getLaunchIntentForPackage(packageName)?.apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            putExtra(EXTRA_OPEN_VOICE, true)
        }

    private fun build(): Notification {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(CHANNEL_ID) == null) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "Voice call", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shown while a voice call with PAI is running"
                    setShowBadge(false)
                }
            )
        }
        val open = openAppIntent()?.let {
            PendingIntent.getActivity(this, 10, it, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        }
        val end = PendingIntent.getService(
            this, 11, Intent(this, VoiceCallService::class.java).setAction(ACTION_END),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL_ID) else Notification.Builder(this)
        @Suppress("DEPRECATION")
        return builder
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("Voice call with PAI")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setCategory(Notification.CATEGORY_CALL)
            .setContentIntent(open)
            .addAction(0, "End", end)
            .build()
    }

    private fun notifyNow() {
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).notify(NOTIFICATION_ID, build())
    }

    // ------------------------------------------------------------------ bubble over other apps

    private fun phaseColor(): Int = when (phase) {
        "speaking" -> Color.parseColor("#2563EB")
        "thinking" -> Color.parseColor("#0EA5E9")
        "muted" -> Color.parseColor("#D97706")
        else -> Color.parseColor("#16A34A")
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun paintBubble() {
        (bubbleCore?.background as? GradientDrawable)?.setColor(phaseColor())
        bubble?.contentDescription = "Voice call with PAI: $text. Tap to open."
        paintCaption()
    }

    /** The newest words beside the bubble, like the caption of the bubble inside the app; hidden while it is dragged. */
    private fun paintCaption() {
        val at = bubbleAt
        if (bubble == null || at == null || dragging) return removeCaption()
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val screen = resources.displayMetrics.widthPixels
        val onRight = at.x + at.width / 2 > screen / 2
        @Suppress("DEPRECATION")
        val lp = WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.WRAP_CONTENT, at.type, at.flags,
            PixelFormat.TRANSLUCENT,
        ).apply {
            // Anchored to the bubble's inner side, so the box grows towards the middle of the screen.
            gravity = Gravity.TOP or (if (onRight) Gravity.RIGHT else Gravity.LEFT)
            x = if (onRight) screen - at.x + dp(4) else at.x + at.width + dp(4)
            y = at.y + dp(8)
        }
        val words = text.substringAfter(" · ") // "PAI is speaking · PAI: ..."; the colour already says the state
        val shown = caption
        try {
            if (shown != null) {
                shown.text = words
                wm.updateViewLayout(shown, lp)
                return
            }
            val box = TextView(this).apply {
                text = words
                setTextColor(Color.parseColor("#111827"))
                textSize = 13f
                maxLines = 2
                maxWidth = dp(220)
                ellipsize = TextUtils.TruncateAt.END
                setPadding(dp(12), dp(8), dp(12), dp(8))
                background = GradientDrawable().apply {
                    setColor(Color.WHITE)
                    cornerRadius = dp(14).toFloat()
                    setStroke(dp(1), Color.parseColor("#E5E7EB"))
                }
                elevation = dp(6).toFloat()
                setOnClickListener { openApp() }
            }
            wm.addView(box, lp)
            caption = box
        } catch (_: Exception) {}
    }

    private fun removeCaption() {
        val v = caption ?: return
        caption = null
        try { (getSystemService(Context.WINDOW_SERVICE) as WindowManager).removeView(v) } catch (_: Exception) {}
    }

    // ------------------------------------------------------------------ approvals over other apps

    private fun showApproval(i: Intent) {
        val a = VoiceApproval(
            taskId = i.getStringExtra(EXTRA_TASK) ?: return,
            title = i.getStringExtra(EXTRA_TITLE) ?: "",
            detail = i.getStringExtra(EXTRA_DETAIL) ?: "",
            risk = i.getStringExtra(EXTRA_RISK) ?: "",
            warning = i.getStringExtra(EXTRA_WARNING) ?: "",
            error = i.getStringExtra(EXTRA_ERROR),
        )
        val shown = canDrawOverlays(this) && popup.show(a)
        val locked = (getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager).isKeyguardLocked
        // The pop-up cannot lie over the lock screen, and without the permission there is none: the notification asks.
        if (!shown || locked) notifyApproval(a)
    }

    private fun notifyApproval(a: VoiceApproval) {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26 && nm.getNotificationChannel(APPROVAL_CHANNEL_ID) == null) {
            nm.createNotificationChannel(
                NotificationChannel(APPROVAL_CHANNEL_ID, "Approvals during a call", NotificationManager.IMPORTANCE_HIGH)
                    .apply { description = "PAI needs your approval to go on with what you asked in a voice call" }
            )
        }
        val open = openAppIntent()?.let {
            PendingIntent.getActivity(this, 12, it, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        }
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, APPROVAL_CHANNEL_ID)
        else @Suppress("DEPRECATION") Notification.Builder(this).setPriority(Notification.PRIORITY_HIGH)
        nm.notify(
            APPROVAL_NOTIFICATION_ID,
            builder
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("PAI needs your approval")
                .setContentText(a.title)
                .setVisibility(Notification.VISIBILITY_PRIVATE) // the lock screen does not say what it is about
                .setContentIntent(open) // answered in the app, after unlocking
                .setAutoCancel(true)
                .build(),
        )
    }

    private fun hideApproval() {
        popup.hide()
        (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).cancel(APPROVAL_NOTIFICATION_ID)
    }

    private fun answer(taskId: String, allow: Boolean) {
        VoiceCallBridge.channel?.invokeMethod("approval", mapOf("taskId" to taskId, "allow" to allow))
    }

    private fun covers(x: Float, y: Float): Boolean =
        popup.covers(x, y) || listOfNotNull(bubble, caption).any { VoiceApprovalPopup.onScreen(it).contains(x.toInt(), y.toInt()) }

    @SuppressLint("ClickableViewAccessibility")
    private fun showBubble() {
        if (bubble != null || !bubbleWanted) return
        if (Build.VERSION.SDK_INT >= 23 && !Settings.canDrawOverlays(this)) return
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val size = dp(60)
        val root = FrameLayout(this)
        val core = ImageView(this).apply {
            setImageResource(android.R.drawable.ic_btn_speak_now)
            setColorFilter(Color.WHITE)
            scaleType = ImageView.ScaleType.CENTER_INSIDE
            setPadding(dp(12), dp(12), dp(12), dp(12))
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(phaseColor()) }
            elevation = dp(6).toFloat()
        }
        root.addView(core, FrameLayout.LayoutParams(dp(48), dp(48), Gravity.CENTER))
        val close = TextView(this).apply {
            text = "×"
            setTextColor(Color.WHITE)
            textSize = 13f
            gravity = Gravity.CENTER
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(Color.parseColor("#DC2626")) }
            contentDescription = "End the voice call"
            elevation = dp(8).toFloat()
            setOnClickListener {
                startService(Intent(this@VoiceCallService, VoiceCallService::class.java).setAction(ACTION_END))
            }
        }
        root.addView(close, FrameLayout.LayoutParams(dp(22), dp(22), Gravity.TOP or Gravity.END))

        @Suppress("DEPRECATION")
        val type = if (Build.VERSION.SDK_INT >= 26) WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else WindowManager.LayoutParams.TYPE_PHONE
        val lp = WindowManager.LayoutParams(
            size, size, type,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            x = resources.displayMetrics.widthPixels - size - dp(12)
            y = (resources.displayMetrics.heightPixels * 0.6).toInt()
        }

        // Drag anywhere; a touch that did not move is a tap that opens PAI on the voice screen.
        val slop = ViewConfiguration.get(this).scaledTouchSlop
        var downX = 0f; var downY = 0f; var startX = 0; var startY = 0; var moved = false
        root.setOnTouchListener { _, e ->
            when (e.action) {
                MotionEvent.ACTION_DOWN -> {
                    downX = e.rawX; downY = e.rawY; startX = lp.x; startY = lp.y; moved = false; true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = e.rawX - downX; val dy = e.rawY - downY
                    if (!moved && (abs(dx) > slop || abs(dy) > slop)) { moved = true; dragging = true; removeCaption() }
                    if (moved) {
                        lp.x = startX + dx.toInt(); lp.y = startY + dy.toInt()
                        try { wm.updateViewLayout(root, lp) } catch (_: Exception) {}
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (!moved) openApp()
                    else {
                        // Snap to the nearer side.
                        val w = resources.displayMetrics.widthPixels
                        lp.x = if (lp.x + size / 2 < w / 2) dp(8) else w - size - dp(8)
                        try { wm.updateViewLayout(root, lp) } catch (_: Exception) {}
                    }
                    dragging = false
                    paintCaption()
                    true
                }
                MotionEvent.ACTION_CANCEL -> { dragging = false; paintCaption(); true }
                else -> false
            }
        }
        try {
            wm.addView(root, lp)
            bubble = root
            bubbleCore = core
            bubbleAt = lp
            paintBubble()
        } catch (e: Exception) {
            bubble = null
            bubbleCore = null
        }
    }

    private fun openApp() {
        val i = openAppIntent() ?: return
        // MainActivity.onNewIntent sees EXTRA_OPEN_VOICE and asks Flutter to show the voice screen.
        try { startActivity(i) } catch (_: Exception) {}
    }

    private fun removeBubble() {
        removeCaption()
        val v = bubble ?: return
        bubble = null
        bubbleCore = null
        bubbleAt = null
        try { (getSystemService(Context.WINDOW_SERVICE) as WindowManager).removeView(v) } catch (_: Exception) {}
    }

    companion object {
        const val CHANNEL = "pai/voice_call"
        const val EXTRA_OPEN_VOICE = "pai_open_voice"
        private const val CHANNEL_ID = "pai_voice_call"
        private const val NOTIFICATION_ID = 7422
        private const val ACTION_UPDATE = "com.example.pai_mobile.voice.UPDATE"
        private const val ACTION_END = "com.example.pai_mobile.voice.END"
        private const val ACTION_SHOW_BUBBLE = "com.example.pai_mobile.voice.SHOW_BUBBLE"
        private const val ACTION_HIDE_BUBBLE = "com.example.pai_mobile.voice.HIDE_BUBBLE"
        private const val ACTION_SHOW_APPROVAL = "com.example.pai_mobile.voice.SHOW_APPROVAL"
        private const val ACTION_HIDE_APPROVAL = "com.example.pai_mobile.voice.HIDE_APPROVAL"
        private const val APPROVAL_CHANNEL_ID = "pai_voice_approval"
        private const val APPROVAL_NOTIFICATION_ID = 7423
        private const val EXTRA_TASK = "taskId"
        private const val EXTRA_TITLE = "title"
        private const val EXTRA_DETAIL = "detail"
        private const val EXTRA_RISK = "risk"
        private const val EXTRA_WARNING = "warning"
        private const val EXTRA_ERROR = "error"
        private const val EXTRA_TEXT = "text"
        private const val EXTRA_PHASE = "phase"
        private const val DEFAULT_TEXT = "Listening"

        @Volatile var running = false
            private set

        fun start(ctx: Context, text: String) {
            val i = Intent(ctx, VoiceCallService::class.java).putExtra(EXTRA_TEXT, text)
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
        }

        fun update(ctx: Context, text: String, phase: String) {
            if (!running) return
            ctx.startService(
                Intent(ctx, VoiceCallService::class.java).setAction(ACTION_UPDATE)
                    .putExtra(EXTRA_TEXT, text).putExtra(EXTRA_PHASE, phase)
            )
        }

        fun showBubble(ctx: Context) {
            if (!running) return
            ctx.startService(Intent(ctx, VoiceCallService::class.java).setAction(ACTION_SHOW_BUBBLE))
        }

        fun hideBubble(ctx: Context) {
            if (!running) return
            ctx.startService(Intent(ctx, VoiceCallService::class.java).setAction(ACTION_HIDE_BUBBLE))
        }

        /** Asks over other apps; true when the pop-up (not only a notification) can be shown. */
        fun showApproval(ctx: Context, fields: Map<String, Any?>): Boolean {
            if (!running) return false
            val i = Intent(ctx, VoiceCallService::class.java).setAction(ACTION_SHOW_APPROVAL)
            for (k in listOf(EXTRA_TASK, EXTRA_TITLE, EXTRA_DETAIL, EXTRA_RISK, EXTRA_WARNING, EXTRA_ERROR)) {
                (fields[k] as? String)?.let { i.putExtra(k, it) }
            }
            ctx.startService(i)
            return canDrawOverlays(ctx)
        }

        fun hideApproval(ctx: Context) {
            if (!running) return
            ctx.startService(Intent(ctx, VoiceCallService::class.java).setAction(ACTION_HIDE_APPROVAL))
        }

        @Volatile private var current: VoiceCallService? = null

        /** True if the screen point (pixels) is on the call's own windows: an agent may never tap those. */
        fun coversPoint(x: Float, y: Float): Boolean = current?.covers(x, y) ?: false

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, VoiceCallService::class.java))
            running = false
        }

        fun canDrawOverlays(ctx: Context): Boolean = Build.VERSION.SDK_INT < 23 || Settings.canDrawOverlays(ctx)
    }
}

/** The service -> Flutter direction (only while the Flutter engine is alive). */
object VoiceCallBridge {
    @Volatile var channel: MethodChannel? = null
}
