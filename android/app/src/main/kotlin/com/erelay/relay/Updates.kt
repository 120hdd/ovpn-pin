package com.erelay.relay

import org.json.JSONArray
import java.net.HttpURLConnection
import java.net.URL

/**
 * Is there a newer Relay for Android than this copy? app/updates.py, on a
 * phone: asked only when somebody presses the button, one GET for the public
 * list of releases, with a User-Agent that names the app and nothing else.
 * Most copies arrive re-shared rather than from the releases page, and one
 * that never hears of a newer build stays on the one it came with.
 *
 * Android's own tags only (android-v*): the desktop's are not this app's to
 * offer. While connected the request goes through the tunnel like anything
 * else the phone sends.
 */
object Updates {

    const val PAGE = "https://github.com/ERelay/ovpn-pin/releases"
    private const val RELEASES = "https://api.github.com/repos/ERelay/ovpn-pin/releases?per_page=30"
    private val TAG = Regex("^android-v(\\d+(?:\\.\\d+){0,3})$")

    /** What the button says. [newer] is null when nothing could be compared. */
    data class Answer(val ok: Boolean, val latest: String = "", val url: String = PAGE,
                      val newer: Boolean = false, val error: String = "")

    /** "1.2.3" or "android-v1.2.3" as four numbers; null for anything else. */
    fun parse(version: String): List<Int>? {
        var text = version.trim()
        TAG.matchEntire(text)?.let { text = it.groupValues[1] }
        text = text.removePrefix("v")
        if (!Regex("^\\d+(?:\\.\\d+){0,3}$").matches(text)) return null
        val n = text.split('.').map { it.toInt() }
        return n + List(4 - n.size) { 0 }
    }

    private fun after(a: List<Int>, b: List<Int>): Boolean {
        for (i in 0 until 4) if (a[i] != b[i]) return a[i] > b[i]
        return false
    }

    /** The newest published Android release in a GitHub list, as (version, tag, page). */
    fun newest(releases: JSONArray): Triple<List<Int>, String, String>? {
        var best: Triple<List<Int>, String, String>? = null
        for (i in 0 until releases.length()) {
            val r = releases.optJSONObject(i) ?: continue
            if (r.optBoolean("draft") || r.optBoolean("prerelease")) continue
            val tag = r.optString("tag_name")
            if (!TAG.matches(tag)) continue
            val v = parse(tag) ?: continue
            val url = r.optString("html_url").takeIf { it.startsWith("https://github.com/") } ?: PAGE
            if (best == null || after(v, best.first)) best = Triple(v, tag, url)
        }
        return best
    }

    fun compare(current: String, releases: JSONArray): Answer {
        val (latest, tag, url) = newest(releases)
            ?: return Answer(false, error = "GitHub did not list an Android release to compare with.")
        val mine = parse(current)
        return Answer(true, TAG.matchEntire(tag)!!.groupValues[1], url,
            newer = mine != null && after(latest, mine))
    }

    /** Blocking: call off the main thread. Never throws. */
    fun check(current: String): Answer = try {
        val c = URL(RELEASES).openConnection() as HttpURLConnection
        c.connectTimeout = 15000
        c.readTimeout = 15000
        c.setRequestProperty("Accept", "application/vnd.github+json")
        c.setRequestProperty("User-Agent", "Relay-update-check")
        try {
            if (c.responseCode != 200) {
                Answer(false, error = "GitHub answered ${c.responseCode}. Try again later.")
            } else {
                compare(current, JSONArray(c.inputStream.bufferedReader().use { it.readText() }))
            }
        } finally {
            c.disconnect()
        }
    } catch (e: Exception) {
        Answer(false, error = "Could not check for a newer version (${e.message ?: e.javaClass.simpleName}).")
    }
}
