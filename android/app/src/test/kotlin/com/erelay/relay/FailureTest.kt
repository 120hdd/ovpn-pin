package com.erelay.relay

import com.erelay.relay.ui.failureSaid
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class FailureTest {

    @Test
    fun aUsedUpMonthIsSaidInWindscribesTermsNotAsAPassword() {
        val why = "windscribe-limit: This Windscribe account has used up its free data " +
            "for the month - 10 of 10 GB, so every server turns it away until it resets on 20 Dec 2026."
        val said = failureSaid(why, "de", emptyMap())
        assertTrue(said, said.startsWith("This Windscribe account has used up its free data"))
        assertTrue(said, !said.contains("manual-setup"))
    }

    @Test
    fun anEmptyLimitStillSaysWhatKindOfFailureItIs() {
        assertEquals("This Windscribe account has used up what it is allowed.",
            failureSaid("windscribe-limit", "de", emptyMap()))
    }

    @Test
    fun aRefusedWindscribeAccountIsToldToSignInAgainNotToFindAManualSetupPage() {
        val said = failureSaid("credentials-refused: 5 of 6 Windscribe exits turned this account away",
            "auto", emptyMap())
        assertTrue(said, said.startsWith("5 of 6 Windscribe exits turned this account away"))
        assertTrue(said, said.contains("Sign in to it again"))
        assertTrue(said, !said.contains("manual-setup"))
    }

    @Test
    fun aPlaceThatRefusedSaysTheAccountIsFine() {
        val said = failureSaid("place-refused: 7 of 7 exits here turned this account away",
            "de", mapOf("de" to "Germany"))
        assertTrue(said, said.contains("account is fine"))
    }

    @Test
    fun aPlainRefusalStillPointsAtTheCredential() {
        val said = failureSaid("credentials-refused: 6 of 6 exits turned this account away",
            "de", emptyMap())
        assertTrue(said, said.contains("manual-setup"))
    }
}
