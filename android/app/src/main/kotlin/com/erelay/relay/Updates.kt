package com.erelay.relay

import org.json.JSONArray
import org.json.JSONObject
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

    const val PAGE = "https://github.com/120hdd/ovpn-pin/releases"

    /**
     * By the repository's number, not its name: the project has moved between
     * owners (ERelay/ovpn-pin answers 301 to where it is now), and a copy
     * that asks by name stops hearing of new versions the day the old name
     * is taken by somebody else.
     */
    private const val RELEASES = "https://api.github.com/repositories/1338867525/releases?per_page=30"
    private val TAG = Regex("^android-v(\\d+(?:\\.\\d+){0,3})$")

    /** What the button says. [newer] is null when nothing could be compared. */
    data class Answer(val ok: Boolean, val latest: String = "", val url: String = PAGE,
                      val newer: Boolean = false, val error: String = "",
                      /** The release's APK on GitHub, or empty when it has none. */
                      val apk: String = "")

    /** The APK in a release's assets: GitHub's own download link only. */
    fun apkOf(release: JSONObject): String {
        val assets = release.optJSONArray("assets") ?: return ""
        for (i in 0 until assets.length()) {
            val a = assets.optJSONObject(i) ?: continue
            val url = a.optString("browser_download_url")
            if (Regex("^relay-android-v[\\w.-]+\\.apk$").matches(a.optString("name")) &&
                url.startsWith("https://github.com/")) return url
        }
        return ""
    }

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
        val release = (0 until releases.length()).mapNotNull { releases.optJSONObject(it) }
            .firstOrNull { it.optString("tag_name") == tag }
        return Answer(true, TAG.matchEntire(tag)!!.groupValues[1], url,
            newer = mine != null && after(latest, mine),
            apk = release?.let(::apkOf).orEmpty())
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

/**
 * Putting a newer release in place: the APK downloaded into the app's cache,
 * then handed to Android's own installer. Android refuses it unless it is
 * signed with the same key as this copy, so a download that was tampered
 * with cannot replace the app; the first time, Android also asks whether
 * Relay may install apps.
 */
object UpdateInstall {

    /** Blocking: call off the main thread. [progress] gets (done, total bytes). */
    fun download(ctx: android.content.Context, url: String,
                 progress: (Long, Long) -> Unit = { _, _ -> }): java.io.File {
        require(url.startsWith("https://github.com/")) { "Not a GitHub download." }
        val dir = java.io.File(ctx.cacheDir, "updates").apply { mkdirs() }
        dir.listFiles()?.forEach { it.delete() }
        val out = java.io.File(dir, "relay.apk")
        val c = URL(url).openConnection() as HttpURLConnection
        c.connectTimeout = 15000
        c.readTimeout = 30000
        c.setRequestProperty("User-Agent", "Relay-update-check")
        try {
            if (c.responseCode != 200) throw java.io.IOException("GitHub answered ${c.responseCode}.")
            val total = c.contentLengthLong
            var done = 0L
            c.inputStream.use { input ->
                out.outputStream().use { o ->
                    val buf = ByteArray(1 shl 16)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        o.write(buf, 0, n)
                        done += n
                        progress(done, total)
                    }
                }
            }
        } finally {
            c.disconnect()
        }
        return out
    }

    /** Android's installer on [apk]. */
    fun install(ctx: android.content.Context, apk: java.io.File) {
        val uri = androidx.core.content.FileProvider.getUriForFile(ctx, ctx.packageName + ".files", apk)
        ctx.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION or
                android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
    }
}
