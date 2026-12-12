package com.pai.agent.accessibility

import android.content.Context
import android.os.Handler
import android.os.Looper
import io.flutter.plugin.common.MethodChannel

/** What the floating panel shows. Pushed by the Flutter side (which owns the sign-in and the API client). */
data class OverlayApproval(
    val taskId: String, val title: String, val detail: String, val risk: String,
    /** The scopes the SERVER allows for this action ("once", "session", "always"); the panel offers only these. */
    val scopes: List<String> = listOf("once"),
    /** The acting agent has other tools that can be approved together for the session. */
    val agentTools: Boolean = false,
)

/** A hands-free voice turn started by the wake word: shown in the panel while the app stays in the background. */
data class OverlayVoice(
    /** "listening" | "thinking" | "speaking" */
    val phase: String,
    /** What PAI heard so far (the user's words), may be empty. */
    val heard: String = "",
)

data class OverlayState(
    val agentId: String? = null,
    val status: String = "No agent is running",
    val agentActive: Boolean = false,
    val approval: OverlayApproval? = null,
    val voice: OverlayVoice? = null,
)

/**
 * The seam between the Accessibility Service (which draws the floating button) and the Flutter app (which
 * talks to the server). The service never holds credentials: every tap becomes an action sent to Flutter
 * over [channel]; if the Flutter engine is not alive (the app was swiped away) the only action offered is
 * "open PAI".
 */
object OverlayHub {
    const val CHANNEL = "pai/overlay"
    private const val PREFS = "pai_overlay"
    private const val KEY_ENABLED = "enabled"

    private val main = Handler(Looper.getMainLooper())

    @Volatile var channel: MethodChannel? = null
    @Volatile var state: OverlayState = OverlayState()
        private set

    /** Set by the service while it runs; called on the main thread whenever [state] or the setting changes. */
    @Volatile var onChanged: (() -> Unit)? = null

    fun isEnabled(ctx: Context): Boolean =
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getBoolean(KEY_ENABLED, true)

    fun setEnabled(ctx: Context, enabled: Boolean) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putBoolean(KEY_ENABLED, enabled).apply()
        notifyChanged()
    }

    /** The agent/approval part comes from Flutter's poll; the voice part is pushed separately, so one never erases the other. */
    fun update(newState: OverlayState) {
        state = newState.copy(voice = state.voice)
        notifyChanged()
    }

    fun setVoice(voice: OverlayVoice?) {
        state = state.copy(voice = voice)
        notifyChanged()
    }

    private fun notifyChanged() {
        main.post { onChanged?.invoke() }
    }

    /** Tell Flutter what the user pressed. Returns false when the app is not running (caller opens it). */
    fun send(action: String, args: Map<String, Any?> = emptyMap()): Boolean {
        val ch = channel ?: return false
        main.post { ch.invokeMethod("action", mapOf("action" to action) + args) }
        return true
    }
}
