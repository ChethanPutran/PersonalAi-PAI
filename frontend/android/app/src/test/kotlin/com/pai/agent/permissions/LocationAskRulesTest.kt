package com.pai.agent.permissions

import org.junit.Assert.assertEquals
import org.junit.Test

class LocationAskRulesTest {
    private fun next(isOn: Boolean = false, onScreen: Boolean = true, userStarted: Boolean = false, sinceNoMs: Long? = null) =
        LocationAskRules.next(isOn, onScreen, userStarted, sinceNoMs)

    @Test fun `nothing is asked while Location is on`() {
        assertEquals(LocationStep.NOTHING, next(isOn = true))
        assertEquals(LocationStep.NOTHING, next(isOn = true, onScreen = false, userStarted = true))
    }

    @Test fun `off with PAI on the screen shows the box, in the background a notification`() {
        assertEquals(LocationStep.ASK, next())
        assertEquals(LocationStep.NOTIFY, next(onScreen = false))
    }

    @Test fun `a no is respected for a minute, except when the user installs the plugin again`() {
        assertEquals(LocationStep.NOTHING, next(sinceNoMs = 5_000))
        assertEquals(LocationStep.NOTHING, next(sinceNoMs = 5_000, onScreen = false))
        assertEquals(LocationStep.ASK, next(sinceNoMs = 5_000, userStarted = true))
        assertEquals(LocationStep.ASK, next(sinceNoMs = LocationAskRules.QUIET_AFTER_NO_MS))
    }
}
