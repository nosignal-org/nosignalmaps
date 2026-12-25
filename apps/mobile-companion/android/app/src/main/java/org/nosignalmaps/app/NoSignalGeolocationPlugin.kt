package org.nosignalmaps.app

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.CancellationSignal
import android.os.Handler
import android.os.Looper
import androidx.core.content.ContextCompat
import com.getcapacitor.JSObject
import com.getcapacitor.PermissionState
import com.getcapacitor.Plugin
import com.getcapacitor.PluginCall
import com.getcapacitor.PluginMethod
import com.getcapacitor.annotation.CapacitorPlugin
import com.getcapacitor.annotation.Permission
import com.getcapacitor.annotation.PermissionCallback
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 100% offline GNSS geolocation plugin using native Android `LocationManager`
 * (ZERO Google Play Services / FusedLocationProviderClient dependency).
 *
 * Requests location permission strictly on-demand when `getCurrentPosition()` is invoked.
 */
@CapacitorPlugin(
    name = "NoSignalGeolocation",
    permissions = [
        Permission(
            alias = "location",
            strings = [
                Manifest.permission.ACCESS_FINE_LOCATION,
                Manifest.permission.ACCESS_COARSE_LOCATION
            ]
        )
    ]
)
class NoSignalGeolocationPlugin : Plugin() {

    private val mainHandler = Handler(Looper.getMainLooper())

    @PluginMethod
    fun getCurrentPosition(call: PluginCall) {
        if (getPermissionState("location") != PermissionState.GRANTED) {
            requestPermissionForAlias("location", call, "onLocationPermissionResult")
            return
        }
        resolvePosition(call)
    }

    @PermissionCallback
    private fun onLocationPermissionResult(call: PluginCall) {
        if (getPermissionState("location") != PermissionState.GRANTED) {
            call.reject("Location permission denied", "PERMISSION_DENIED")
            return
        }
        resolvePosition(call)
    }

    @SuppressLint("MissingPermission")
    private fun resolvePosition(call: PluginCall) {
        val lm = context.getSystemService(Context.LOCATION_SERVICE) as? LocationManager
        if (lm == null) {
            call.reject("LocationManager unavailable", "LOCATION_UNAVAILABLE")
            return
        }

        val provider = selectBestProvider(lm)
        if (provider == null) {
            call.reject("No enabled GNSS/location provider found", "PROVIDER_DISABLED")
            return
        }

        val delivered = AtomicBoolean(false)
        fun finish(loc: Location?) {
            if (!delivered.compareAndSet(false, true)) return
            if (loc != null) {
                call.resolve(locationToJs(loc))
            } else {
                val fallback = bestLastKnownLocation(lm)
                if (fallback != null) {
                    call.resolve(locationToJs(fallback))
                } else {
                    call.reject("Timed out waiting for GNSS fix", "LOCATION_TIMEOUT")
                }
            }
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            val cancelSignal = CancellationSignal()
            val timeoutRunnable = Runnable {
                cancelSignal.cancel()
                finish(null)
            }
            mainHandler.postDelayed(timeoutRunnable, FIX_TIMEOUT_MS)
            try {
                lm.getCurrentLocation(
                    provider,
                    cancelSignal,
                    ContextCompat.getMainExecutor(context)
                ) { loc ->
                    mainHandler.removeCallbacks(timeoutRunnable)
                    finish(loc)
                }
            } catch (e: Exception) {
                mainHandler.removeCallbacks(timeoutRunnable)
                finish(bestLastKnownLocation(lm))
            }
        } else {
            val listener = object : LocationListener {
                override fun onLocationChanged(location: Location) {
                    runCatching { lm.removeUpdates(this) }
                    finish(location)
                }
            }
            val timeoutRunnable = Runnable {
                runCatching { lm.removeUpdates(listener) }
                finish(null)
            }
            mainHandler.postDelayed(timeoutRunnable, FIX_TIMEOUT_MS)
            try {
                lm.requestLocationUpdates(provider, 0L, 0f, listener, Looper.getMainLooper())
            } catch (_: Exception) {
                mainHandler.removeCallbacks(timeoutRunnable)
                finish(bestLastKnownLocation(lm))
            }
        }
    }

    private fun selectBestProvider(lm: LocationManager): String? {
        if (lm.isProviderEnabled(LocationManager.GPS_PROVIDER)) {
            return LocationManager.GPS_PROVIDER
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            lm.isProviderEnabled(LocationManager.FUSED_PROVIDER)
        ) {
            return LocationManager.FUSED_PROVIDER
        }
        if (lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER)) {
            return LocationManager.NETWORK_PROVIDER
        }
        return null
    }

    @SuppressLint("MissingPermission")
    private fun bestLastKnownLocation(lm: LocationManager): Location? {
        val candidates = listOf(
            LocationManager.GPS_PROVIDER,
            LocationManager.NETWORK_PROVIDER,
            LocationManager.PASSIVE_PROVIDER
        ).mapNotNull { p -> runCatching { lm.getLastKnownLocation(p) }.getOrNull() }
        return candidates.maxByOrNull { it.time }
    }

    companion object {
        private const val FIX_TIMEOUT_MS = 10_000L

        fun locationToJs(loc: Location): JSObject {
            val fmt = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
                timeZone = TimeZone.getTimeZone("UTC")
            }
            val ts = if (loc.time > 0L) loc.time else System.currentTimeMillis()
            return JSObject()
                .put("lat", loc.latitude)
                .put("lon", loc.longitude)
                .put("altM", if (loc.hasAltitude()) loc.altitude else JSObject.NULL)
                .put("accuracyM", loc.accuracy.toDouble())
                .put("speedMps", if (loc.hasSpeed()) loc.speed.toDouble() else JSObject.NULL)
                .put("timestampIso", fmt.format(Date(ts)))
        }
    }
}
