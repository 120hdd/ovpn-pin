package com.erelay.relay.data

import com.erelay.relay.Updates
import org.json.JSONArray

/**
 * What changed, for the window shown once after an update.
 *
 * whatsnew.json at the top of the repository is the one list - the desktop
 * app and the release page read it too - copied into the app's assets at
 * build time. Each entry is one release of one app; this reads the Android
 * ones. A copy shows the releases newer than the last version it showed, up
 * to the one running, newest first, and never again after that.
 */
object WhatsNew {
    const val ASSET = "whatsnew.json"
    private const val PLATFORM = "android"
    private const val MAX_ITEMS = 12
    private const val MAX_LINE = 300
    const val MAX_SHOWN = 3

    data class Entry(val version: String, val date: String, val items: List<String>)

    /** The Android entries in the list, with anything malformed left out. Never throws. */
    fun parse(json: String): List<Entry> = try {
        val array = JSONArray(json)
        buildList {
            for (i in 0 until array.length()) {
                val e = array.optJSONObject(i) ?: continue
                if (e.optString("platform") != PLATFORM) continue
                val version = e.optString("version").trim()
                if (Updates.parse(version) == null) continue
                val raw = e.optJSONArray("items") ?: continue
                val items = buildList {
                    for (j in 0 until raw.length()) {
                        val line = raw.optString(j).trim()
                        if (line.isNotEmpty()) add(line.take(MAX_LINE))
                    }
                }.take(MAX_ITEMS)
                if (items.isEmpty()) continue
                add(Entry(version, e.optString("date").take(10), items))
            }
        }
    } catch (e: Exception) {
        emptyList()
    }

    private fun after(a: List<Int>, b: List<Int>): Boolean {
        for (i in 0 until 4) if (a[i] != b[i]) return a[i] > b[i]
        return false
    }

    /**
     * The releases not shown yet, newest first. [seen] is the version last
     * shown (null when none); [current] the one running. A development copy
     * has no version and so nothing; an entry newer than the running copy is
     * not news yet, because the list ships ahead of the build that reads it.
     */
    fun pick(entries: List<Entry>, seen: String?, current: String, limit: Int = MAX_SHOWN): List<Entry> {
        val now = Updates.parse(current) ?: return emptyList()
        val before = seen?.let { Updates.parse(it) } ?: listOf(0, 0, 0, 0)
        return entries
            .filter { e ->
                val v = Updates.parse(e.version) ?: return@filter false
                after(v, before) && !after(v, now)
            }
            .sortedWith { a, b ->
                val x = Updates.parse(a.version)!!
                val y = Updates.parse(b.version)!!
                if (after(x, y)) -1 else if (after(y, x)) 1 else 0
            }
            .take(limit)
    }
}
