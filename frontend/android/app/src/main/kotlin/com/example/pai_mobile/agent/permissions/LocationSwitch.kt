package com.pai.agent.permissions

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.location.LocationManager
import android.os.Build
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import androidx.core.location.LocationManagerCompat
import com.google.android.gms.common.api.ResolvableApiException
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.LocationSettingsRequest
import com.google.android.gms.location.Priority
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** What to do about the phone's Location switch before something needs a position. */
enum class LocationStep { NOTHING, ASK, NOTIFY }

/** When the user is asked to turn Location on (pure, unit tested). */
object LocationAskRules {
    /** After a "No thanks", a request does not ask again for this long; the user's own install or enable does. */
    const val QUIET_AFTER_NO_MS = 60_000L

    fun next(isOn: Boolean, onScreen: Boolean, userStarted: Boolean, sinceNoMs: Long?): LocationStep = when {
        isOn -> LocationStep.NOTHING
        !userStarted && sinceNoMs != null && sinceNoMs < QUIET_AFTER_NO_MS -> LocationStep.NOTHING
        onScreen -> LocationStep.ASK
        else -> LocationStep.NOTIFY
    }
}

/**
 * The phone's Location switch. The location PERMISSION says PAI may use the position; the switch says the phone finds
 * one at all. Android never offers to turn it on by itself: an app has to ask for the system's own box, and only an app
 * on the screen may. In the background the user gets a notification that opens the Location settings.
 */
class LocationSwitch(private val activity: Activity, private val onScreen: () -> Boolean) {

    private var waiting: CompletableDeferred<Unit>? = null
    private var refusedAt: Long? = null

    fun isOn(): Boolean =
        LocationManagerCompat.isLocationEnabled(activity.getSystemService(Context.LOCATION_SERVICE) as LocationManager)

    /**
     * Location is on, or the user turned it on now. Waits for the answer at most [ANSWER_MS]: the backend waits for the
     * plugin only so long. `userStarted`: the user is installing or enabling the plugin (not a request using it).
     */
    suspend fun ensureOn(userStarted: Boolean): Boolean = withContext(Dispatchers.Main) {
        val sinceNo = refusedAt?.let { SystemClock.elapsedRealtime() - it }
        when (LocationAskRules.next(isOn(), onScreen(), userStarted, sinceNo)) {
            LocationStep.NOTHING -> {}
            LocationStep.NOTIFY -> notifyOff()
            LocationStep.ASK -> {
                val answer = waiting ?: CompletableDeferred<Unit>().also { waiting = it; showBox() }
                withTimeoutOrNull(ANSWER_MS) { answer.await() }
            }
        }
        isOn()
    }

    /** Call from MainActivity.onActivityResult: the box was answered, or the user came back from the settings. */
    fun onActivityResult(requestCode: Int) {
        if (requestCode == REQUEST_CODE) answered()
    }

    private fun answered() {
        refusedAt = if (isOn()) null else SystemClock.elapsedRealtime()
        waiting?.complete(Unit)
        waiting = null
    }

    private fun showBox() {
        val wanted = LocationSettingsRequest.Builder()
            .addLocationRequest(LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, INTERVAL_MS).build())
            .setAlwaysShow(true)               // "OK / No thanks", without a "never" that would hide the box for good
            .build()
        LocationServices.getSettingsClient(activity).checkLocationSettings(wanted)
            .addOnSuccessListener { answered() }
            .addOnFailureListener { e ->
                val shown = e is ResolvableApiException && tryTo { e.startResolutionForResult(activity, REQUEST_CODE) }
                // A phone without Google Play services has no such box: the Location page of the settings instead.
                if (!shown && !tryTo { @Suppress("DEPRECATION") activity.startActivityForResult(settings(), REQUEST_CODE) }) answered()
            }
    }

    private fun tryTo(show: () -> Unit): Boolean = try {
        show()
        true
    } catch (e: Exception) {
        Log.w(TAG, "could not ask for Location", e)
        false
    }

    private fun settings() = Intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS)

    /** Android drops it silently when the user does not allow PAI's notifications; the request still says why it failed. */
    private fun notifyOff() {
        val nm = activity.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL_ID, "Location is off", NotificationManager.IMPORTANCE_HIGH)
                .apply { description = "Shown when a request needs your location and Location is turned off" })
        }
        val open = PendingIntent.getActivity(activity.applicationContext, 0, settings(), PendingIntent.FLAG_IMMUTABLE)
        @Suppress("DEPRECATION")
        val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(activity.applicationContext, CHANNEL_ID)
                      else Notification.Builder(activity.applicationContext)
        nm.notify(NOTIFICATION_ID, builder
            .setSmallIcon(android.R.drawable.ic_menu_mylocation)
            .setContentTitle("Location is turned off")
            .setContentText("PAI needs it for your request. Tap to turn it on, then ask again.")
            .setContentIntent(open)
            .setAutoCancel(true)
            .build())
    }

    companion object {
        const val REQUEST_CODE = 0x10CA
        const val PERMISSION = "location"      // the logical permission of a plugin that reads the position
        private const val TAG = "PaiLocationSwitch"
        private const val ANSWER_MS = 20_000L
        private const val INTERVAL_MS = 10_000L
        private const val CHANNEL_ID = "pai_location"
        private const val NOTIFICATION_ID = 7431
    }
}
