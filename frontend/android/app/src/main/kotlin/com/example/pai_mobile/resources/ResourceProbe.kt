package com.example.pai_mobile.resources

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.TrafficStats
import android.os.BatteryManager
import android.os.Build
import android.os.Debug
import android.os.Environment
import android.os.PowerManager
import android.os.Process
import android.os.StatFs
import android.os.SystemClock
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel

/**
 * Reads cheap, aggregate device figures for the backend (Dart side: lib/device/resource_reporter.dart).
 * Platform APIs only, no permissions beyond ACCESS_NETWORK_STATE. Every probe is isolated: a failing one yields
 * null for its field and never throws. Machine-wide CPU use is not readable by apps on modern Android, so
 * cpu.percent is always null; only this app's own CPU share is reported (pai.cpu_percent).
 */
class ResourceProbe(private val context: Context) : MethodChannel.MethodCallHandler {

    companion object {
        const val CHANNEL = "pai/resources"
    }

    // Previous readings for rate / delta figures (null until the second sample).
    private var lastAtMs: Long? = null
    private var lastRx: Long? = null
    private var lastTx: Long? = null
    private var lastProcCpuMs: Long? = null

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "sample" -> result.success(sample())
            "profile" -> result.success(profile())
            else -> result.notImplemented()
        }
    }

    private fun <T> safe(block: () -> T?): T? = try { block() } catch (_: Throwable) { null }

    private fun memoryInfo(): ActivityManager.MemoryInfo? = safe {
        val am = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        ActivityManager.MemoryInfo().also { am.getMemoryInfo(it) }
    }

    private fun battery(): Intent? = safe {
        context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
    }

    private fun socModel(): String? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S) return null      // SOC_MODEL exists from API 31
        return safe { Build.SOC_MODEL.takeIf { it.isNotBlank() && it != Build.UNKNOWN } }
    }

    fun profile(): Map<String, Any?> {
        val mem = memoryInfo()
        val stat = safe { StatFs(Environment.getDataDirectory().path) }
        val hasBattery = safe { battery()?.getBooleanExtra(BatteryManager.EXTRA_PRESENT, false) } ?: false
        return mapOf(
            "cpu_model" to (socModel() ?: safe { Build.HARDWARE }),
            "cores" to Runtime.getRuntime().availableProcessors(),
            "ram_total" to mem?.totalMem,
            "disk_total" to safe { stat?.totalBytes },
            "gpus" to emptyList<Any>(),
            "has_battery" to hasBattery,
            "os" to "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT})",
        )
    }

    fun sample(): Map<String, Any?> {
        val nowMs = SystemClock.elapsedRealtime()
        val dtMs = lastAtMs?.let { nowMs - it }?.takeIf { it > 0 }

        // --- this app's CPU share (of one core-second budget across all cores) ---
        val procCpuMs = safe { Process.getElapsedCpuTime() }
        val cores = Runtime.getRuntime().availableProcessors()
        val paiCpu: Double? = if (procCpuMs != null && dtMs != null && lastProcCpuMs != null) {
            val used = (procCpuMs - lastProcCpuMs!!).toDouble()
            (used / dtMs / cores * 100.0).coerceIn(0.0, 100.0)
        } else null
        val rss: Long? = safe {
            val info = Debug.MemoryInfo()
            Debug.getMemoryInfo(info)
            info.totalPss.toLong() * 1024L          // PSS is the closest cheap figure to resident size
        }

        // --- network ---
        val rx = safe { TrafficStats.getTotalRxBytes().takeIf { it != TrafficStats.UNSUPPORTED.toLong() } }
        val tx = safe { TrafficStats.getTotalTxBytes().takeIf { it != TrafficStats.UNSUPPORTED.toLong() } }
        val rxBps: Double? = if (rx != null && lastRx != null && dtMs != null && rx >= lastRx!!)
            (rx - lastRx!!) * 1000.0 / dtMs else null
        val txBps: Double? = if (tx != null && lastTx != null && dtMs != null && tx >= lastTx!!)
            (tx - lastTx!!) * 1000.0 / dtMs else null

        lastAtMs = nowMs
        lastProcCpuMs = procCpuMs
        lastRx = rx
        lastTx = tx

        val mem = memoryInfo()
        val stat = safe { StatFs(Environment.getDataDirectory().path) }
        val power = safe { context.getSystemService(Context.POWER_SERVICE) as PowerManager }

        return mapOf(
            "v" to 1,
            "cpu" to mapOf("percent" to null, "load1" to null, "cores" to cores),
            "memory" to mem?.let { mapOf("total" to it.totalMem, "available" to it.availMem) },
            "disk" to stat?.let { s -> safe { mapOf("total" to s.totalBytes, "free" to s.availableBytes) } },
            "gpus" to emptyList<Any>(),
            "network" to network(rxBps, txBps),
            "battery" to batteryMap(power),
            "thermal" to thermal(power),
            "pai" to mapOf("cpu_percent" to paiCpu, "rss" to rss),
        )
    }

    private fun network(rxBps: Double?, txBps: Double?): Map<String, Any?> {
        var kind = "unknown"
        var metered: Boolean? = null
        safe {
            val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            val net = cm.activeNetwork
            val caps = if (net != null) cm.getNetworkCapabilities(net) else null
            if (caps == null) {
                kind = "none"
            } else {
                kind = when {
                    caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
                    caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
                    caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
                    else -> "other"
                }
                metered = !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)
            }
        }
        return mapOf("kind" to kind, "metered" to metered, "rx_bps" to rxBps, "tx_bps" to txBps)
    }

    private fun batteryMap(power: PowerManager?): Map<String, Any?>? {
        val intent = battery() ?: return null
        if (!intent.getBooleanExtra(BatteryManager.EXTRA_PRESENT, true)) return null
        val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
        if (level < 0 || scale <= 0) return null
        val status = intent.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        val charging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
            status == BatteryManager.BATTERY_STATUS_FULL
        return mapOf(
            "percent" to (level * 100.0 / scale),
            "charging" to charging,
            "power_save" to safe { power?.isPowerSaveMode },
        )
    }

    private fun thermal(power: PowerManager?): String? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q || power == null) return null
        return safe {
            when (power.currentThermalStatus) {
                PowerManager.THERMAL_STATUS_NONE -> "none"
                PowerManager.THERMAL_STATUS_LIGHT -> "light"
                PowerManager.THERMAL_STATUS_MODERATE -> "moderate"
                PowerManager.THERMAL_STATUS_SEVERE -> "severe"
                PowerManager.THERMAL_STATUS_CRITICAL,
                PowerManager.THERMAL_STATUS_EMERGENCY,
                PowerManager.THERMAL_STATUS_SHUTDOWN -> "critical"
                else -> null
            }
        }
    }
}
