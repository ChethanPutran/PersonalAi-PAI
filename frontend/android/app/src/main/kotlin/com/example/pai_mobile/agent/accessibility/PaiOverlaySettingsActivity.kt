package com.pai.agent.accessibility

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.Switch
import android.widget.TextView
import com.example.pai_mobile.R

/**
 * The page behind the gear next to "PAI computer control" in Android Settings > Accessibility. Plain views
 * on purpose: it must work even when the Flutter app is not running.
 */
class PaiOverlaySettingsActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = (20 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(pad, pad, pad, pad) }

        root.addView(TextView(this).apply { text = "PAI computer control"; textSize = 20f })
        root.addView(TextView(this).apply {
            text = "While this is on, PAI can read the screen and tap, type and scroll when you ask it to control " +
                "your phone. The floating button gives you quick controls over any app: talk to PAI, see what the " +
                "agent is doing, stop it, and approve or deny what it asks to do."
            setPadding(0, pad / 2, 0, pad / 2)
        })
        root.addView(Switch(this).apply {
            text = getString(R.string.pai_overlay_switch)
            isChecked = OverlayHub.isEnabled(this@PaiOverlaySettingsActivity)
            setOnCheckedChangeListener { _, on -> OverlayHub.setEnabled(this@PaiOverlaySettingsActivity, on) }
        })
        root.addView(Button(this).apply {
            text = "Open PAI"
            setOnClickListener {
                packageManager.getLaunchIntentForPackage(packageName)?.let {
                    it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK); startActivity(it)
                }
                finish()
            }
        })
        root.gravity = Gravity.START
        setContentView(root)
    }
}
