package com.erelay.relay

import com.erelay.relay.data.WhatsNew
import org.junit.Assert.assertEquals
import org.junit.Test

class WhatsNewTest {
    private val list = """[
      {"platform":"android","version":"0.3.63","date":"2026-12-12","items":["a"]},
      {"platform":"android","version":"0.4.0","date":"2026-12-16","items":["  b  ","",  "c"]},
      {"platform":"android","version":"0.4.1","items":["d"]},
      {"platform":"desktop","version":"0.4.0","items":["not for the phone"]},
      {"platform":"android","version":"soon","items":["x"]},
      {"platform":"android","version":"0.4.2","items":[]}
    ]"""

    private fun versions(e: List<WhatsNew.Entry>) = e.map { it.version }

    @Test fun onlyThisAppsWellFormedEntries() {
        val got = WhatsNew.parse(list)
        assertEquals(listOf("0.3.63", "0.4.0", "0.4.1"), versions(got))
        assertEquals(listOf("b", "c"), got[1].items)
    }

    @Test fun brokenJsonSaysNothing() {
        assertEquals(emptyList<WhatsNew.Entry>(), WhatsNew.parse("{not json"))
    }

    @Test fun oneReleaseSinceTheLastSeen() {
        val got = WhatsNew.pick(WhatsNew.parse(list), "0.3.63", "0.4.0")
        assertEquals(listOf("0.4.0"), versions(got))
    }

    @Test fun aSkippedReleaseIsReadToo_newestFirst() {
        val got = WhatsNew.pick(WhatsNew.parse(list), "0.3.0", "0.4.1")
        assertEquals(listOf("0.4.1", "0.4.0", "0.3.63"), versions(got))
    }

    @Test fun nothingOnceShown_orAheadOfTheBuild() {
        assertEquals(emptyList<String>(), versions(WhatsNew.pick(WhatsNew.parse(list), "0.4.0", "0.4.0")))
        assertEquals(emptyList<String>(), versions(WhatsNew.pick(WhatsNew.parse(list), "0.3.63", "0.3.63")))
    }

    @Test fun numbersNotText() {
        // 0.3.63 is after 0.3.7: the phone's versions went 0.3.6, 0.3.61, 0.3.62.
        val e = WhatsNew.parse("""[{"platform":"android","version":"0.3.63","items":["a"]}]""")
        assertEquals(listOf("0.3.63"), versions(WhatsNew.pick(e, "0.3.7", "0.3.63")))
    }

    @Test fun aDevelopmentCopyHasNothing() {
        assertEquals(emptyList<String>(), versions(WhatsNew.pick(WhatsNew.parse(list), null, "")))
    }

    @Test fun theRepositorysOwnListParses() {
        val text = java.io.File("../../whatsnew.json").takeIf { it.exists() }?.readText() ?: return
        assertEquals(true, WhatsNew.parse(text).isNotEmpty())
    }
}
