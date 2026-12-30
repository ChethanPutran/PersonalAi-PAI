package com.example.pai_mobile.voice

import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.SystemClock
import android.text.method.ScrollingMovementMethod
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView

/** What the pop-up asks about: the server's masked summary, worded by Flutter (`OutsideApproval` in voice_call.dart). */
data class VoiceApproval(
    val taskId: String,
    val title: String,
    val detail: String,
    val risk: String,
    val warning: String,
    val error: String?,
)

/**
 * Asks for an approval of the running voice call over other apps (PAI-FE-012). It only reports the tap: Flutter sends
 * the answer to the server, which checks it again.
 *
 * SAFETY: [covers] lets the accessibility service refuse an agent's tap on this window, a tap through another app's
 * window lying on top is ignored, and the buttons do nothing for the first moment, so a tap meant for the app
 * underneath cannot approve anything.
 */
class VoiceApprovalPopup(
    private val ctx: Context,
    private val onAnswer: (taskId: String, allow: Boolean) -> Unit,
    private val onOpen: () -> Unit,
) {
    private val wm = ctx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private var root: View? = null

    private fun dp(v: Int): Int = (v * ctx.resources.displayMetrics.density).toInt()

    /** False when Android refused the window. */
    fun show(a: VoiceApproval): Boolean {
        hide()
        val shownAt = SystemClock.elapsedRealtime()
        val card = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(18), dp(16), dp(18), dp(12))
            background = GradientDrawable().apply { setColor(Color.WHITE); cornerRadius = dp(16).toFloat() }
            elevation = dp(12).toFloat()
        }
        card.addView(line("PAI needs your approval · ${a.risk}", 12f, "#6B7280"))
        card.addView(line(a.title, 17f, "#111827", bold = true))
        if (a.detail.isNotBlank()) {
            card.addView(line(a.detail, 14f, "#374151").apply {
                typeface = Typeface.MONOSPACE
                maxLines = MAX_DETAIL_LINES
                movementMethod = ScrollingMovementMethod() // everything can be read before approving
                isVerticalScrollBarEnabled = true
                background = GradientDrawable().apply { setColor(Color.parseColor("#F3F4F6")); cornerRadius = dp(8).toFloat() }
                setPadding(dp(10), dp(8), dp(10), dp(8))
            })
        }
        if (a.warning.isNotBlank()) card.addView(line(a.warning, 13f, "#B45309"))
        val note = line(a.error ?: "", 13f, "#B91C1C").apply { visibility = if (a.error == null) View.GONE else View.VISIBLE }
        card.addView(note)

        val buttons = LinearLayout(ctx).apply { gravity = Gravity.END }
        val all = mutableListOf<Button>()
        fun button(label: String, color: String, onTap: () -> Unit) {
            val b = Button(ctx, null, android.R.attr.borderlessButtonStyle).apply {
                text = label
                isAllCaps = false
                setTextColor(Color.parseColor(color))
                filterTouchesWhenObscured = true
                setOnClickListener { if (SystemClock.elapsedRealtime() - shownAt >= GUARD_MS) onTap() }
            }
            all += b
            buttons.addView(b)
        }
        fun answer(allow: Boolean) {
            all.forEach { it.isEnabled = false } // one answer; an error shows the question again
            note.apply { text = "Sending…"; setTextColor(Color.parseColor("#6B7280")); visibility = View.VISIBLE }
            onAnswer(a.taskId, allow)
        }
        button("Open PAI", "#6B7280") { onOpen() }
        button("Deny", "#B91C1C") { answer(false) }
        button("Allow once", "#2563EB") { answer(true) }
        card.addView(buttons)

        @Suppress("DEPRECATION")
        val type = if (Build.VERSION.SDK_INT >= 26) WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else WindowManager.LayoutParams.TYPE_PHONE
        val width = minOf(ctx.resources.displayMetrics.widthPixels - dp(24), dp(420))
        val lp = WindowManager.LayoutParams(
            width, WindowManager.LayoutParams.WRAP_CONTENT, type,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE, PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            y = dp(40)
        }
        return try {
            wm.addView(card, lp)
            root = card
            true
        } catch (e: Exception) {
            false
        }
    }

    fun hide() {
        val v = root ?: return
        root = null
        try { wm.removeView(v) } catch (_: Exception) {}
    }

    fun covers(x: Float, y: Float): Boolean = root?.let { onScreen(it).contains(x.toInt(), y.toInt()) } ?: false

    private fun line(value: String, size: Float, color: String, bold: Boolean = false) = TextView(ctx).apply {
        text = value
        textSize = size
        setTextColor(Color.parseColor(color))
        if (bold) setTypeface(typeface, Typeface.BOLD)
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT,
        ).apply { bottomMargin = dp(8) }
    }

    companion object {
        private const val GUARD_MS = 700L
        private const val MAX_DETAIL_LINES = 8

        fun onScreen(v: View): Rect {
            val at = IntArray(2)
            v.getLocationOnScreen(at)
            return Rect(at[0], at[1], at[0] + v.width, at[1] + v.height)
        }
    }
}
