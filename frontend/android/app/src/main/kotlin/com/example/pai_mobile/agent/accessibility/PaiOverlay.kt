package com.pai.agent.accessibility

import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import kotlin.math.abs

/**
 * The floating PAI button and its small panel, drawn as accessibility overlay windows (no "draw over other
 * apps" permission needed: the user's switch for the Accessibility Service is the permission).
 *
 *  - button: drag it anywhere, tap it to open or close the panel;
 *  - panel: what the agent is doing, Talk, Stop agent, and (only while the server waits for the user) the
 *    pending approval (opens by itself when one arrives) with Deny / Allow once / this session / always,
 *    limited to what the server allows.
 *
 * SAFETY: the agent can tap the screen too. [coversPoint] lets the service refuse any gesture that lands on
 * this UI, so an agent (or injected text steering it) can never press Approve for itself.
 */
class PaiOverlay(private val ctx: Context) {
    private val wm = ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val density = ctx.resources.displayMetrics.density
    private fun dp(v: Int) = (v * density).toInt()

    private var button: View? = null
    private var panel: LinearLayout? = null
    private var panelOpen = false
    private var buttonX = 0
    private var buttonY = dp(240)

    private val buttonSize get() = dp(52)

    /** The approval the panel was last opened for on its own (so closing it by hand does not reopen it). */
    private var autoOpenedFor: String? = null

    /** The panel was opened by a wake-word voice turn (it closes by itself when the turn ends, unless the user opened it). */
    private var autoOpenedForVoice = false

    fun show() {
        if (button != null) { render(); return }
        val b = TextView(ctx).apply {
            text = "PAI"
            textSize = 12f
            setTextColor(Color.WHITE)
            gravity = Gravity.CENTER
            background = GradientDrawable().apply { shape = GradientDrawable.OVAL; setColor(Color.parseColor("#E61A73E8")) }
            elevation = dp(6).toFloat()
            contentDescription = "PAI controls"
        }
        val lp = overlayParams(buttonSize, buttonSize).apply { x = buttonX; y = buttonY }
        b.setOnTouchListener(dragAndTap(lp, b))
        try { wm.addView(b, lp); button = b } catch (_: Exception) { return }
        render()
    }

    fun hide() {
        closePanel()
        button?.let { try { wm.removeView(it) } catch (_: Exception) {} }
        button = null
    }

    fun toggle() { if (panelOpen) closePanel() else openPanel() }

    /** Re-draw from [OverlayHub.state]. */
    fun render() {
        // A pending approval must be seen without tapping the button: open the panel once per request.
        val pending = OverlayHub.state.approval?.taskId
        if (pending == null) {
            if (autoOpenedFor != null) closePanel()     // the request is gone (answered, or the app took over): tidy up
            autoOpenedFor = null
        }
        else if (pending != autoOpenedFor && button != null) {
            autoOpenedFor = pending
            if (panel == null) openPanel()
        }
        // A wake-word voice turn: show the panel without tapping anything, and tidy up when the turn is over.
        if (OverlayHub.state.voice != null) {
            if (!autoOpenedForVoice && button != null) {
                autoOpenedForVoice = true
                if (panel == null) openPanel()
            }
        } else if (autoOpenedForVoice) {
            autoOpenedForVoice = false
            if (pending == null) closePanel()
        }
        val p = panel ?: return
        buildPanel(p)
    }

    /** True if the screen point (pixels) is on the button or the open panel. */
    fun coversPoint(x: Float, y: Float): Boolean {
        val slop = dp(8)
        for (v in listOfNotNull(button, panel)) {
            val loc = IntArray(2)
            v.getLocationOnScreen(loc)
            val r = Rect(loc[0] - slop, loc[1] - slop, loc[0] + v.width + slop, loc[1] + v.height + slop)
            if (r.contains(x.toInt(), y.toInt())) return true
        }
        return false
    }

    // ------------------------------------------------------------------ panel

    private fun openPanel() {
        if (panel != null || button == null) return
        val p = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(12), dp(14), dp(12))
            background = GradientDrawable().apply { cornerRadius = dp(16).toFloat(); setColor(Color.parseColor("#F2202124")) }
            elevation = dp(8).toFloat()
        }
        val lp = overlayParams(dp(260), WindowManager.LayoutParams.WRAP_CONTENT).apply {
            val screenW = ctx.resources.displayMetrics.widthPixels
            x = if (buttonX > screenW / 2) screenW - dp(260) - dp(8) else dp(8)
            y = (buttonY + buttonSize + dp(8))
        }
        try { wm.addView(p, lp); panel = p; panelOpen = true } catch (_: Exception) { return }
        buildPanel(p)
    }

    private fun closePanel() {
        panel?.let { try { wm.removeView(it) } catch (_: Exception) {} }
        panel = null
        panelOpen = false
    }

    private fun label(text: String, size: Float, color: String = "#FFFFFF", bold: Boolean = false) = TextView(ctx).apply {
        this.text = text; textSize = size; setTextColor(Color.parseColor(color))
        if (bold) setTypeface(typeface, android.graphics.Typeface.BOLD)
    }

    private fun action(text: String, color: String, onClick: () -> Unit) = Button(ctx).apply {
        this.text = text; isAllCaps = false; setTextColor(Color.WHITE)
        background = GradientDrawable().apply { cornerRadius = dp(10).toFloat(); setColor(Color.parseColor(color)) }
        setOnClickListener { onClick() }
        layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply { setMargins(dp(3), dp(6), dp(3), 0) }
    }

    private fun wide(text: String, color: String, onClick: () -> Unit) = action(text, color, onClick).apply {
        layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { setMargins(dp(3), dp(6), dp(3), 0) }
    }

    private fun row(vararg v: View) = LinearLayout(ctx).apply {
        orientation = LinearLayout.HORIZONTAL
        v.forEach { addView(it) }
    }

    private fun buildPanel(p: LinearLayout) {
        p.removeAllViews()
        val s = OverlayHub.state
        val appAlive = OverlayHub.channel != null
        p.addView(label("PAI", 14f, bold = true))
        p.addView(label(if (appAlive) s.status else "Open PAI to see and control your agent", 13f, "#DADCE0"))

        s.voice?.let { v ->
            p.addView(label(when (v.phase) { "thinking" -> "Thinking…"; "speaking" -> "Speaking…"; else -> "Listening…" }, 15f, "#8AB4F8", bold = true).apply { setPadding(0, dp(10), 0, 0) })
            if (v.heard.isNotBlank()) p.addView(label("“${v.heard}”", 13f, "#DADCE0"))
            p.addView(wide("End voice", "#D93025") { OverlayHub.send("voice_end") })
        }

        s.approval?.let { a ->
            p.addView(label("Needs your approval", 12f, if (a.risk == "high" || a.risk == "critical") "#F28B82" else "#FDD663", bold = true).apply { setPadding(0, dp(10), 0, 0) })
            p.addView(label(a.title, 14f, bold = true))
            if (a.detail.isNotBlank()) p.addView(label(a.detail, 12f, "#BDC1C6"))
            fun decide(scope: String, withTools: Boolean = false) {
                OverlayHub.send("approve", mapOf("taskId" to a.taskId, "scope" to scope, "agentTools" to withTools))
                closePanel()
            }
            p.addView(row(
                action("Deny", "#5F6368") { OverlayHub.send("deny", mapOf("taskId" to a.taskId)); closePanel() },
                action("Allow once", "#1E8E3E") { decide("once") },
            ))
            if ("session" in a.scopes) {
                p.addView(wide("Allow for this session", "#188038") { decide("session") })
                if (a.agentTools) p.addView(wide("Session: also the agent's other tools", "#137333") { decide("session", true) })
            }
            if ("always" in a.scopes) p.addView(wide("Always allow", "#0B8043") { decide("always") })
        }

        p.addView(row(
            action("Talk", "#1A73E8") { talk() },
            if (s.agentActive) action("Stop agent", "#D93025") { OverlayHub.send("stop", mapOf("agentId" to s.agentId)); closePanel() }
            else action("Open PAI", "#5F6368") { openApp(); closePanel() },
        ))
        p.addView(action("Close", "#3C4043") { closePanel() }.apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { setMargins(dp(3), dp(6), dp(3), 0) }
        })
    }

    /** Speaking needs the microphone, which Android only gives to an app in the foreground: bring PAI forward. */
    private fun talk() {
        openApp()
        OverlayHub.send("talk")
        closePanel()
    }

    private fun openApp() {
        val i = ctx.packageManager.getLaunchIntentForPackage(ctx.packageName) ?: return
        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT)
        try { ctx.startActivity(i) } catch (_: Exception) {}
    }

    // ------------------------------------------------------------------ plumbing

    private fun overlayParams(w: Int, h: Int) = WindowManager.LayoutParams(
        w, h,
        WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
        PixelFormat.TRANSLUCENT,
    ).apply { gravity = Gravity.TOP or Gravity.START }

    private fun dragAndTap(lp: WindowManager.LayoutParams, v: View): View.OnTouchListener {
        var downX = 0f; var downY = 0f; var startX = 0; var startY = 0; var moved = false
        return View.OnTouchListener { _, e ->
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> { downX = e.rawX; downY = e.rawY; startX = lp.x; startY = lp.y; moved = false; true }
                MotionEvent.ACTION_MOVE -> {
                    val dx = e.rawX - downX; val dy = e.rawY - downY
                    if (abs(dx) > dp(6) || abs(dy) > dp(6)) moved = true
                    if (moved) {
                        lp.x = (startX + dx).toInt(); lp.y = (startY + dy).toInt()
                        try { wm.updateViewLayout(v, lp) } catch (_: Exception) {}
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    if (moved) { buttonX = lp.x; buttonY = lp.y; if (panelOpen) { closePanel(); openPanel() } }
                    else toggle()
                    true
                }
                else -> false
            }
        }
    }
}
