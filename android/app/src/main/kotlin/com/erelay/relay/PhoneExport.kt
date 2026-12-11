package com.erelay.relay

import org.json.JSONArray
import org.json.JSONObject

/**
 * "Export for phones": up to twelve servers as one sing-box profile.
 *
 * app/phoneexport.py, on a phone, and the same file: an http-over-TLS
 * outbound per server with the name checked and never sent (disable_sni), a
 * urltest group over them, DoH to an address detoured through the group, a
 * tun inbound, and UDP refused so QUIC falls back to TCP at once. sing-box,
 * Hiddify and NekoBox import it as one profile; the phone uses whichever
 * server answers fastest.
 *
 * Twelve, not more, on purpose: the group asks every server in it whether
 * it answers, on a timer, with the account's password, and a provider
 * counts each of those as a login. Each server keeps its own provider's
 * login - a Windscribe exit opened with the Surfshark one comes up and
 * refuses everything.
 *
 * The file holds those logins in the clear, which is what a client needs.
 * The screen says so before it writes one.
 */
object PhoneExport {

    const val MAX_SERVERS = 12

    class Invalid(message: String) : Exception(message)

    /** One server: its pinned address, the name its certificate serves, and a login. */
    data class Server(val ip: String, val name: String, val user: String, val password: String, val port: Int = 443)

    /**
     * The user's own relay server's Shadowsocks, as its key gives it: the
     * port that exits at the server. With one, every exit is reached through
     * it - the phone that imports the file dials the relay, and the relay
     * dials the exit - so the line sees only the relay. The desktop's
     * "Through relay".
     */
    data class Relay(val server: String, val port: Int, val method: String, val password: String)

    private val NAME_OK = Regex("^[\\p{L}\\p{N}_ .\\-]{1,60}$")
    private val RESERVED = setOf("con", "prn", "aux", "nul") +
        (1..9).map { "com$it" } + (1..9).map { "lpt$it" }

    /** The file name without its extension, or [Invalid] in words for the screen. */
    fun cleanName(raw: String): String {
        var name = raw.trim()
        if (name.lowercase().endsWith(".json")) name = name.dropLast(5).trimEnd()
        if (name.isEmpty()) throw Invalid("Give the file a name.")
        if (!NAME_OK.matches(name) || name.startsWith(".") || name.endsWith(".")) {
            throw Invalid("Use letters, digits, spaces, dots, dashes and underscores only, up to 60 characters.")
        }
        if (name.lowercase() in RESERVED) throw Invalid("Windows keeps that name for itself. Choose another.")
        return name
    }

    /** de-fra.prod.surfshark.com + 138.199.19.157 -> de-fra-138.199.19.157, as the desktop tags them. */
    fun tagFor(name: String, ip: String): String = name.substringBefore('.') + "-" + ip

    fun build(servers: List<Server>, interval: String = "30m", relay: Relay? = null): JSONObject {
        if (servers.isEmpty()) throw Invalid("Choose at least one server.")
        if (servers.size > MAX_SERVERS) throw Invalid("At most $MAX_SERVERS servers in one file.")
        val outs = JSONArray()
        val tags = mutableListOf<String>()
        for (s in servers) {
            val tag = tagFor(s.name, s.ip)
            if (tag in tags) continue
            tags += tag
            outs.put(JSONObject()
                .put("type", "http")
                .put("tag", tag)
                .put("server", s.ip)
                .put("server_port", s.port)
                .put("username", s.user)
                .put("password", s.password)
                .put("tls", JSONObject()
                    .put("enabled", true)
                    .put("server_name", s.name)
                    .put("disable_sni", true))
                .apply { if (relay != null) put("detour", "relay") })
        }
        if (relay != null) {
            outs.put(JSONObject()
                .put("type", "shadowsocks")
                .put("tag", "relay")
                .put("server", relay.server)
                .put("server_port", relay.port)
                .put("method", relay.method)
                .put("password", relay.password))
        }
        outs.put(JSONObject()
            .put("type", "urltest")
            .put("tag", "exit")
            .put("outbounds", JSONArray(tags))
            // An address, not a name: DNS is detoured through this group, so
            // a test that needed a name resolved could never start.
            .put("url", "https://1.1.1.1/cdn-cgi/trace")
            .put("interval", interval)
            .put("tolerance", 100))
        return JSONObject()
            .put("log", JSONObject().put("level", "warn"))
            .put("dns", JSONObject()
                .put("servers", JSONArray().put(JSONObject()
                    .put("type", "https").put("tag", "doh")
                    .put("server", "1.1.1.1").put("detour", "exit")))
                .put("strategy", "ipv4_only"))
            .put("inbounds", JSONArray().put(JSONObject()
                .put("type", "tun").put("tag", "tun-in")
                .put("address", JSONArray().put("172.19.0.1/30"))
                .put("mtu", 9000).put("auto_route", true)))
            .put("outbounds", outs)
            .put("route", JSONObject()
                .put("final", "exit")
                .put("auto_detect_interface", true)
                .put("rules", JSONArray()
                    .put(JSONObject().put("action", "sniff"))
                    .put(JSONObject().put("protocol", "dns").put("action", "hijack-dns"))
                    .put(JSONObject().put("network", "udp").put("action", "reject"))))
    }

    /** The text written to the file: indented, with a newline at the end, slashes left alone. */
    fun text(config: JSONObject): String = config.toString(2).replace("\\/", "/") + "\n"
}
