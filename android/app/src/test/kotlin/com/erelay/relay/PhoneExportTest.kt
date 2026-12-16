package com.erelay.relay

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

class PhoneExportTest {

    private val ss = PhoneExport.Server("138.199.19.157", "de-fra.prod.surfshark.com", "ss-user", "ss-pass")
    private val ws = PhoneExport.Server("146.70.191.194", "ae-003.totallyacdn.com", "ws-user", "ws-pass")

    private fun refused(block: () -> Unit): String {
        try {
            block()
        } catch (e: PhoneExport.Invalid) {
            return e.message ?: ""
        }
        fail("not refused")
        return ""
    }

    @Test
    fun theDesktopsShape() {
        val c = PhoneExport.build(listOf(ss, ws))
        val outs = c.getJSONArray("outbounds")
        assertEquals(3, outs.length())
        val first = outs.getJSONObject(0)
        assertEquals("http", first.getString("type"))
        assertEquals("de-fra-138.199.19.157", first.getString("tag"))
        assertEquals("138.199.19.157", first.getString("server"))
        assertEquals(443, first.getInt("server_port"))
        val tls = first.getJSONObject("tls")
        assertEquals("de-fra.prod.surfshark.com", tls.getString("server_name"))
        assertTrue(tls.getBoolean("disable_sni"))
        val group = outs.getJSONObject(2)
        assertEquals("urltest", group.getString("type"))
        assertEquals("exit", group.getString("tag"))
        assertEquals(2, group.getJSONArray("outbounds").length())
        assertEquals("https://1.1.1.1/cdn-cgi/trace", group.getString("url"))
        assertEquals("exit", c.getJSONObject("route").getString("final"))
        assertEquals("exit", c.getJSONObject("dns").getJSONArray("servers").getJSONObject(0).getString("detour"))
        assertEquals("udp", c.getJSONObject("route").getJSONArray("rules").getJSONObject(2).getString("network"))
    }

    @Test
    fun throughTheRelayEachExitIsAShadowsocksPortOnTheServer() {
        // No detour and no relay node: clients that import nodes drop a
        // detour, and a relay node is a way out in Iran.
        val c = PhoneExport.buildSlots(listOf(
            PhoneExport.Slot("de-fra-138.199.19.157", "46.29.34.53", 8401, "chacha20-ietf-poly1305", "k"),
            PhoneExport.Slot("ae-003-146.70.191.194", "46.29.34.53", 8402, "chacha20-ietf-poly1305", "k")))
        val outs = c.getJSONArray("outbounds")
        assertEquals(3, outs.length())
        for (i in 0..1) {
            val o = outs.getJSONObject(i)
            assertEquals("shadowsocks", o.getString("type"))
            assertEquals("46.29.34.53", o.getString("server"))
            assertEquals(8401 + i, o.getInt("server_port"))
            assertFalse(o.has("detour"))
        }
        val group = outs.getJSONObject(2).getJSONArray("outbounds")
        assertEquals(listOf("de-fra-138.199.19.157", "ae-003-146.70.191.194"), (0 until group.length()).map { group.getString(it) })
        // Routing and DNS as the straight file has them.
        val straight = PhoneExport.build(listOf(ss))
        assertEquals(straight.getJSONObject("route").toString(), c.getJSONObject("route").toString())
        assertEquals(straight.getJSONObject("dns").toString(), c.getJSONObject("dns").toString())
    }

    @Test
    fun straightHasNoDetour() {
        val outs = PhoneExport.build(listOf(ss)).getJSONArray("outbounds")
        assertFalse(outs.getJSONObject(0).has("detour"))
    }

    @Test
    fun eachServerKeepsItsOwnLogin() {
        val outs = PhoneExport.build(listOf(ss, ws)).getJSONArray("outbounds")
        assertEquals("ss-user", outs.getJSONObject(0).getString("username"))
        assertEquals("ws-user", outs.getJSONObject(1).getString("username"))
        assertEquals("ws-pass", outs.getJSONObject(1).getString("password"))
    }

    @Test
    fun twelveAtMostAndOneAtLeast() {
        val twelve = (1..12).map { ss.copy(ip = "10.0.0.$it") }
        assertEquals(13, PhoneExport.build(twelve).getJSONArray("outbounds").length())
        assertTrue(refused { PhoneExport.build(twelve + ss) }.contains("12"))
        assertTrue(refused { PhoneExport.build(emptyList()) }.contains("at least"))
    }

    @Test
    fun theSameServerTwiceIsOnce() {
        assertEquals(2, PhoneExport.build(listOf(ss, ss)).getJSONArray("outbounds").length())
    }

    @Test
    fun names() {
        assertEquals("my phone", PhoneExport.cleanName("  my phone.json "))
        assertEquals("relay-de-2026-12-05", PhoneExport.cleanName("relay-de-2026-12-05"))
        refused { PhoneExport.cleanName("") }
        refused { PhoneExport.cleanName("a/b") }
        refused { PhoneExport.cleanName(".hidden") }
        refused { PhoneExport.cleanName("con") }
        refused { PhoneExport.cleanName("x".repeat(61)) }
    }

    @Test
    fun theTextParsesBackAndKeepsSlashes() {
        val t = PhoneExport.text(PhoneExport.build(listOf(ss)))
        assertTrue(t.endsWith("\n"))
        assertFalse(t.contains("\\/"))
        assertEquals("exit", JSONObject(t).getJSONObject("route").getString("final"))
    }
}
