package com.erelay.relay

import android.app.AppOpsManager
import android.content.Context
import android.location.Location
import android.location.LocationManager
import android.os.Build
import android.os.Process
import android.os.SystemClock
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Geo spoof on the phone: while connected, every app asking where the phone
 * is hears the exit's position instead.
 *
 * Android allows this to exactly one app at a time, the one picked under
 * Developer options -> Select mock location app. Picked, Relay puts test
 * providers in place of GPS and network location (and fused, which most apps
 * and browsers actually read, on Android 12 and up) and feeds them the exit's
 * coordinates every couple of seconds - often enough that an app asking for
 * a fresh fix gets one. Not picked, Android refuses, and [allowed] says so
 * before anything is tried.
 *
 * The time zone is the one part that cannot follow: only system apps may set
 * it. A page that compares the zone with the address still sees Tehran.
 */
class GeoMock(private val ctx: Context) {

    private val lm = ctx.getSystemService(LocationManager::class.java)
    private var job: Job? = null
    private val added = mutableSetOf<String>()

    private val providers: List<String> = buildList {
        add(LocationManager.GPS_PROVIDER)
        add(LocationManager.NETWORK_PROVIDER)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) add(LocationManager.FUSED_PROVIDER)
    }

    /** Whether Relay is the mock location app, which is the whole permission. */
    fun allowed(): Boolean = Companion.allowed(ctx)

    /** Report (lat, lon) from now on, until [stop]. */
    fun start(scope: CoroutineScope, lat: Double, lon: Double) {
        stop()
        if (!allowed()) {
            Log.i(TAG, "geo: Relay is not the mock location app, so the position is left alone")
            return
        }
        for (p in providers) {
            try {
                try { lm.removeTestProvider(p) } catch (e: Exception) { /* none of ours */ }
                @Suppress("DEPRECATION")
                lm.addTestProvider(p, false, false, false, false, true, true, true,
                    android.location.Criteria.POWER_LOW, android.location.Criteria.ACCURACY_FINE)
                lm.setTestProviderEnabled(p, true)
                added += p
            } catch (e: Exception) {
                Log.w(TAG, "geo: could not stand in for $p: ${e.message}")
            }
        }
        if (added.isEmpty()) return
        Log.i(TAG, "geo: reporting %.3f, %.3f through ${added.joinToString()}".format(lat, lon))
        job = scope.launch {
            while (isActive) {
                for (p in added.toList()) push(p, lat, lon)
                delay(2000)
            }
        }
    }

    private fun push(provider: String, lat: Double, lon: Double) {
        val fix = Location(provider).apply {
            latitude = lat
            longitude = lon
            // A city-sized answer rather than a pin: what a network fix for
            // that address would honestly claim.
            accuracy = if (provider == LocationManager.GPS_PROVIDER) 12f else 25f
            altitude = 0.0
            time = System.currentTimeMillis()
            elapsedRealtimeNanos = SystemClock.elapsedRealtimeNanos()
        }
        try {
            lm.setTestProviderLocation(provider, fix)
        } catch (e: Exception) {
            Log.w(TAG, "geo: $provider refused a fix: ${e.message}")
        }
    }

    /** The real position back. Safe to call when nothing was started. */
    fun stop() {
        job?.cancel()
        job = null
        for (p in added) {
            try {
                lm.setTestProviderEnabled(p, false)
                lm.removeTestProvider(p)
            } catch (e: Exception) {
                // Already gone: the mock app was changed meanwhile.
            }
        }
        if (added.isNotEmpty()) Log.i(TAG, "geo: real position back")
        added.clear()
    }

    companion object {
        private const val TAG = "Relay"

        fun allowed(ctx: Context): Boolean = try {
            val ops = ctx.getSystemService(AppOpsManager::class.java)
            @Suppress("DEPRECATION")
            val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ops.unsafeCheckOpNoThrow(AppOpsManager.OPSTR_MOCK_LOCATION, Process.myUid(), ctx.packageName)
            } else {
                ops.checkOpNoThrow(AppOpsManager.OPSTR_MOCK_LOCATION, Process.myUid(), ctx.packageName)
            }
            mode == AppOpsManager.MODE_ALLOWED
        } catch (e: Exception) {
            false
        }
    }
}
