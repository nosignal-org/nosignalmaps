package org.nosignalmaps.app

import androidx.biometric.BiometricManager
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import java.security.SecureRandom
import java.util.concurrent.atomic.AtomicBoolean

data class BiometricAuthResult(
    val authenticated: Boolean,
    val method: String,
    val error: String? = null,
    val errorCode: Int? = null,
    val warning: String? = null
)

/**
 * Restricts local control-plane requests to strict loopback hosts (`127.0.0.1`, `::1`, `localhost`)
 * authenticated with a per-launch 32-byte random hex bearer token compared in constant time.
 */
class LoopbackSessionGuard(
    val token: String = generateToken()
) {
    val authorizationHeaderValue: String
        get() = "Bearer $token"

    fun authorizeControlRequest(remoteHost: String, authorizationHeader: String?): Boolean {
        if (!isLoopbackHost(remoteHost)) return false
        if (token.isEmpty()) return false
        val rawHeader = authorizationHeader?.trim() ?: return false
        val spaceIdx = rawHeader.indexOf(' ')
        if (spaceIdx <= 0) return false
        val scheme = rawHeader.substring(0, spaceIdx).lowercase()
        if (scheme != "bearer") return false
        val presentedToken = rawHeader.substring(spaceIdx + 1).trim()
        if (presentedToken.isEmpty()) return false
        return constantTimeEquals(presentedToken, token)
    }

    companion object {
        const val TOKEN_BYTE_LENGTH = 32
        private val HEX_CHARS = "0123456789abcdef".toCharArray()
        private val secureRandom = SecureRandom()

        val shared: LoopbackSessionGuard = LoopbackSessionGuard()

        fun generateToken(): String {
            val bytes = ByteArray(TOKEN_BYTE_LENGTH)
            secureRandom.nextBytes(bytes)
            val sb = StringBuilder(TOKEN_BYTE_LENGTH * 2)
            for (b in bytes) {
                val value = b.toInt() and 0xFF
                sb.append(HEX_CHARS[value ushr 4])
                sb.append(HEX_CHARS[value and 0x0F])
            }
            return sb.toString()
        }

        /**
         * Returns `true` only for literal loopback hosts (`127.0.0.1`, `::1`, `localhost`).
         * Rejects RFC1918 LAN/hotspot addresses (e.g. `192.168.43.1`, `10.0.0.5`) and wildcards (`0.0.0.0`).
         */
        fun isLoopbackHost(host: String): Boolean {
            var normalized = host.trim().lowercase()
            if (normalized.startsWith("[") && normalized.endsWith("]")) {
                normalized = normalized.substring(1, normalized.length - 1)
            }
            return normalized == "127.0.0.1" || normalized == "::1" || normalized == "localhost"
        }

        private fun constantTimeEquals(lhs: String, rhs: String): Boolean {
            val a = lhs.toByteArray(Charsets.UTF_8)
            val b = rhs.toByteArray(Charsets.UTF_8)
            val maxLen = maxOf(a.size, b.size)
            var diff = a.size xor b.size
            for (i in 0 until maxLen) {
                val ab = if (i < a.size) a[i].toInt() and 0xFF else 0
                val bb = if (i < b.size) b[i].toInt() and 0xFF else 0
                diff = diff or (ab xor bb)
            }
            return diff == 0
        }
    }
}

/**
 * Offline Android biometric guard using [BiometricPrompt] with
 * [BiometricManager.Authenticators.BIOMETRIC_STRONG] and
 * [BiometricManager.Authenticators.DEVICE_CREDENTIAL] fallback (zero cloud dependency).
 */
object NoSignalBiometricGuard {
    const val METHOD_NAME = "BiometricPrompt.BIOMETRIC_STRONG|DEVICE_CREDENTIAL"
    const val METHOD_UNLOCKED_FIELD_DEVICE = "unlocked_field_device"
    const val ALLOWED_AUTHENTICATORS =
        BiometricManager.Authenticators.BIOMETRIC_STRONG or
            BiometricManager.Authenticators.DEVICE_CREDENTIAL

    fun authenticateOperator(
        activity: FragmentActivity,
        reason: String = "Authenticate to unlock local map controls",
        title: String = "Operator Authentication",
        subtitle: String? = null,
        allowUnlockedDevice: Boolean = true,
        onResult: (BiometricAuthResult) -> Unit
    ) {
        val delivered = AtomicBoolean(false)
        fun complete(result: BiometricAuthResult) {
            if (delivered.compareAndSet(false, true)) {
                onResult(result)
            }
        }

        val effectiveReason = reason.trim().ifEmpty {
            "Authenticate to unlock local map controls"
        }
        val effectiveTitle = title.trim().ifEmpty {
            "Operator Authentication"
        }

        val biometricManager = BiometricManager.from(activity)
        val canAuth = biometricManager.canAuthenticate(ALLOWED_AUTHENTICATORS)
        if (canAuth != BiometricManager.BIOMETRIC_SUCCESS) {
            val isUnlockedNoCredential =
                canAuth == BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED ||
                    canAuth == BiometricManager.BIOMETRIC_ERROR_NO_HARDWARE ||
                    canAuth == BiometricManager.BIOMETRIC_ERROR_HW_UNAVAILABLE
            if (allowUnlockedDevice && isUnlockedNoCredential) {
                complete(
                    BiometricAuthResult(
                        authenticated = true,
                        method = METHOD_UNLOCKED_FIELD_DEVICE,
                        errorCode = canAuth,
                        warning = describeCapabilityStatus(canAuth)
                    )
                )
            } else {
                complete(
                    BiometricAuthResult(
                        authenticated = false,
                        method = METHOD_NAME,
                        error = describeCapabilityStatus(canAuth),
                        errorCode = canAuth
                    )
                )
            }
            return
        }

        activity.runOnUiThread {
            try {
                val executor = ContextCompat.getMainExecutor(activity)
                val prompt = BiometricPrompt(
                    activity,
                    executor,
                    object : BiometricPrompt.AuthenticationCallback() {
                        override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                            super.onAuthenticationSucceeded(result)
                            complete(
                                BiometricAuthResult(
                                    authenticated = true,
                                    method = METHOD_NAME
                                )
                            )
                        }

                        override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                            super.onAuthenticationError(errorCode, errString)
                            complete(
                                BiometricAuthResult(
                                    authenticated = false,
                                    method = METHOD_NAME,
                                    error = errString.toString(),
                                    errorCode = errorCode
                                )
                            )
                        }

                        override fun onAuthenticationFailed() {
                            super.onAuthenticationFailed()
                            // Allow the user to retry within the active system prompt.
                        }
                    }
                )

                val infoBuilder = BiometricPrompt.PromptInfo.Builder()
                    .setTitle(effectiveTitle)
                    .setDescription(effectiveReason)
                    .setAllowedAuthenticators(ALLOWED_AUTHENTICATORS)

                if (!subtitle.isNullOrBlank()) {
                    infoBuilder.setSubtitle(subtitle.trim())
                }

                prompt.authenticate(infoBuilder.build())
            } catch (ex: Exception) {
                complete(
                    BiometricAuthResult(
                        authenticated = false,
                        method = METHOD_NAME,
                        error = ex.message ?: "Failed to present biometric prompt"
                    )
                )
            }
        }
    }

    private fun describeCapabilityStatus(status: Int): String = when (status) {
        BiometricManager.BIOMETRIC_ERROR_NO_HARDWARE -> "No biometric hardware available"
        BiometricManager.BIOMETRIC_ERROR_HW_UNAVAILABLE -> "Biometric hardware temporarily unavailable"
        BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED -> "No biometric or device credential enrolled"
        BiometricManager.BIOMETRIC_ERROR_SECURITY_UPDATE_REQUIRED -> "Security update required for biometrics"
        BiometricManager.BIOMETRIC_ERROR_UNSUPPORTED -> "Biometric authentication configuration unsupported"
        BiometricManager.BIOMETRIC_STATUS_UNKNOWN -> "Biometric status unknown"
        else -> "Biometric authentication unavailable (status=$status)"
    }
}
