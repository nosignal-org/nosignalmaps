package org.nosignalmaps.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * AND-10: Verifies LoopbackSessionGuard CSPRNG token generation, loopback host allowlist,
 * and constant-time Bearer token validation.
 */
class LoopbackSessionGuardTest {

    @Test
    fun generates64HexCharCsprngTokens() {
        val t1 = LoopbackSessionGuard.generateToken()
        val t2 = LoopbackSessionGuard.generateToken()
        assertEquals(64, t1.length)
        assertEquals(64, t2.length)
        assertTrue(t1.matches(Regex("^[0-9a-f]{64}$")))
        assertNotEquals(t1, t2)
    }

    @Test
    fun acceptsLoopbackHostsWithExactBearerToken() {
        val guard = LoopbackSessionGuard()
        val header = guard.authorizationHeaderValue
        assertTrue(guard.authorizeControlRequest("127.0.0.1", header))
        assertTrue(guard.authorizeControlRequest("::1", header))
        assertTrue(guard.authorizeControlRequest("[::1]", header))
        assertTrue(guard.authorizeControlRequest("localhost", header))
        assertTrue(guard.authorizeControlRequest("127.0.0.1", "bearer ${guard.token}"))
    }

    @Test
    fun rejectsNonLoopbackHostsMissingHeaderAndMutatedToken() {
        val guard = LoopbackSessionGuard()
        val validHeader = guard.authorizationHeaderValue

        // Non-loopback peers MUST fail closed
        assertFalse(guard.authorizeControlRequest("192.168.43.1", validHeader))
        assertFalse(guard.authorizeControlRequest("10.0.0.2", validHeader))
        assertFalse(guard.authorizeControlRequest("0.0.0.0", validHeader))
        assertFalse(guard.authorizeControlRequest("172.16.0.1", validHeader))

        // Missing or wrong scheme headers MUST fail closed
        assertFalse(guard.authorizeControlRequest("127.0.0.1", null))
        assertFalse(guard.authorizeControlRequest("127.0.0.1", ""))
        assertFalse(guard.authorizeControlRequest("127.0.0.1", "Basic ${guard.token}"))
        assertFalse(guard.authorizeControlRequest("127.0.0.1", guard.token))

        // Single-character mutation MUST fail closed
        val flippedLast = if (guard.token.last() == 'a') 'b' else 'a'
        val mutated = guard.token.dropLast(1) + flippedLast
        assertFalse(guard.authorizeControlRequest("127.0.0.1", "Bearer $mutated"))
        assertFalse(guard.authorizeControlRequest("127.0.0.1", "Bearer ${guard.token.dropLast(2)}"))
    }
}
