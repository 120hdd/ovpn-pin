package com.erelay.relay.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.graphics.drawable.toBitmap
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.erelay.relay.data.InstalledApp
import com.erelay.relay.data.RelayCore
import com.erelay.relay.data.Said
import com.erelay.relay.data.SplitMode
import com.erelay.relay.ui.theme.Mono
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/*
 * Settings → Routing, the desktop's screen on a phone. Its first card, how
 * Windows is sent through Relay, has no place here - Android always goes by
 * the tunnel. The rest is the same: what happens if it drops, and the split
 * tunnel. The split itself is the service's and the core's (RelayVpnService
 * .splitInto, mobile/core/split.go); this only reads and writes its prefs,
 * and like the desktop's Apply, a change is used from the next connect.
 */

private val SPLIT_SAID = mapOf(
    SplitMode.OFF to "Everything goes through Relay.",
    SplitMode.BYPASS to "Everything goes through Relay except what is listed here, which goes straight out.",
    SplitMode.ONLY to "Only what is listed here goes through Relay. Everything else goes straight out.",
)

@Composable
fun ColumnScope.RoutingScreen(core: RelayCore, allowLan: Boolean, onApps: () -> Unit, onSites: () -> Unit) {
    val plan by core.split.collectAsStateWithLifecycle()
    val pending by core.splitPending.collectAsStateWithLifecycle()
    var lanSaid by remember { mutableStateOf("") }

    SetCap("If it drops")
    SetGroup { AlwaysOnRow() }
    Text("Turn on Always-on VPN there, and Block connections without VPN with it: Android then keeps " +
        "everything off the internet whenever Relay is not connected.",
        style = Type.rowNote, modifier = Modifier.padding(horizontal = 4.dp, vertical = 8.dp))

    SetCap("This phone")
    SetGroup {
        SRow("Reach the local network", "printer, router, NAS and adb stay reachable", Glyph.wifi,
            end = {
                Toggle(allowLan, { on ->
                    val up = core.setAllowLan(on)
                    lanSaid = if (up) "Takes effect on the next connect." else ""
                })
            })
    }
    SaidLine(lanSaid, modifier = Modifier.padding(horizontal = 4.dp))

    SetCap("Split tunnel")
    SetGroup {
        Column(Modifier.padding(12.dp)) {
            Segment(SplitMode.entries, plan.mode, { it.label }, { core.setSplitMode(it) })
            Text(SPLIT_SAID.getValue(plan.mode), style = Type.rowNote,
                modifier = Modifier.padding(start = 2.dp, end = 2.dp, top = 10.dp))
        }
        Column(Modifier.alpha(if (plan.mode == SplitMode.OFF) 0.45f else 1f)) {
            RowLine()
            SRow("Iranian sites and apps", "banks, shops and apps that refuse a foreign address",
                Glyph.mapPin, end = { Toggle(plan.iran, { core.setSplitIran(it) }) })
            RowLine()
            SRow("Apps", when (plan.apps.size) {
                0 -> "none chosen"
                1 -> "1 chosen"
                else -> "${plan.apps.size} chosen"
            }, Glyph.phone, tag = plan.apps.size.takeIf { it > 0 }?.toString(), onClick = onApps)
            RowLine()
            SRow("Sites", when (plan.domains.size) {
                0 -> "no domains or addresses"
                1 -> "1 domain or address"
                else -> "${plan.domains.size} domains or addresses"
            }, Glyph.globe, tag = plan.domains.size.takeIf { it > 0 }?.toString(), onClick = onSites)
        }
    }
    when {
        plan.mode != SplitMode.OFF && plan.empty ->
            SaidLine("Nothing is listed, so everything still goes through Relay.", bad = true,
                modifier = Modifier.padding(horizontal = 4.dp))
        pending -> SaidLine("Changed while connected: used from the next connect.",
            modifier = Modifier.padding(horizontal = 4.dp))
    }
}

/** An app's own icon, drawn small, read off the main thread. */
@Composable
private fun AppIcon(pkg: String) {
    val context = LocalContext.current
    val icon by produceState<ImageBitmap?>(null, pkg) {
        value = withContext(Dispatchers.IO) {
            try {
                context.packageManager.getApplicationIcon(pkg).toBitmap(96, 96).asImageBitmap()
            } catch (e: Exception) {
                null
            }
        }
    }
    Box(Modifier.size(36.dp).clip(RoundedCornerShape(9.dp)).background(Tone.card2)) {
        icon?.let { Image(it, null, Modifier.size(36.dp)) }
    }
}

/** Routing → Apps: every launchable app, with a switch each; the chosen ones first. */
@Composable
fun ColumnScope.SplitAppsScreen(core: RelayCore) {
    val plan by core.split.collectAsStateWithLifecycle()
    var query by remember { mutableStateOf("") }
    val apps by produceState<List<InstalledApp>?>(null) { value = core.installedApps() }
    // Laid out once per search, so a row does not jump to the top under the
    // finger that just switched it on.
    val order = remember(apps, query) {
        val q = query.trim().lowercase()
        apps.orEmpty()
            .filter { q.isEmpty() || it.label.lowercase().contains(q) || it.pkg.contains(q) }
            .sortedWith(compareBy({ it.pkg !in plan.apps }, { it.label.lowercase() }))
    }
    Column(Modifier.padding(horizontal = 16.dp)) {
        Text(if (plan.mode == SplitMode.ONLY) "The apps switched on go through Relay; the rest go straight out."
            else "The apps switched on go straight out, not through Relay.",
            style = Type.rowNote, modifier = Modifier.padding(start = 4.dp, end = 4.dp, bottom = 10.dp))
        Field(query, { query = it }, "Search the apps")
        SetCap("Apps", end = if (apps == null) "" else "${plan.apps.size} of ${apps.orEmpty().size}")
    }
    LazyColumn(Modifier.fillMaxWidth().weight(1f).padding(horizontal = 16.dp)) {
        if (apps == null) item { Text("Reading the apps…", style = Type.rowNote, modifier = Modifier.padding(8.dp)) }
        items(order, key = { it.pkg }) { a ->
            val on = a.pkg in plan.apps
            Row(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).press { core.setSplitApp(a.pkg, !on) }
                    .padding(horizontal = 6.dp, vertical = 9.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                AppIcon(a.pkg)
                Spacer(Modifier.width(14.dp))
                Column(Modifier.weight(1f)) {
                    Text(a.label, style = Type.rowName, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(if (a.iranian && plan.iran) "on the Iranian list already" else a.pkg,
                        style = Type.rowNote.copy(color = if (a.iranian && plan.iran) Tone.teal else Tone.textOff),
                        maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
                Spacer(Modifier.width(10.dp))
                Toggle(on, { core.setSplitApp(a.pkg, it) })
            }
        }
        item { Spacer(Modifier.height(24.dp)) }
    }
}

/** Routing → Sites: domains, addresses and ranges, added by typing them. */
@Composable
fun ColumnScope.SplitSitesScreen(core: RelayCore) {
    val plan by core.split.collectAsStateWithLifecycle()
    val scope = rememberCoroutineScope()
    var text by remember { mutableStateOf("") }
    var said by remember { mutableStateOf<Said?>(null) }

    Text("A domain takes every name under it: example.com covers www.example.com too. Addresses " +
        "and ranges like 5.6.0.0/16 work as well, and several can be pasted at once.",
        style = Type.rowNote, modifier = Modifier.padding(horizontal = 4.dp, vertical = 4.dp))
    Spacer(Modifier.height(8.dp))
    Row(verticalAlignment = Alignment.CenterVertically) {
        Field(text, { text = it }, "example.com", Modifier.weight(1f), mono = true)
        Spacer(Modifier.width(8.dp))
        Btn("Add", {
            scope.launch {
                val got = core.addSplitDomain(text)
                said = got
                if (got.ok) text = ""
            }
        }, enabled = text.isNotBlank(), strong = true)
    }
    said?.let { SaidLine(it.text, bad = !it.ok, modifier = Modifier.padding(horizontal = 4.dp)) }

    SetCap("Sites", end = "${plan.domains.size}")
    if (plan.domains.isEmpty()) {
        Text("Nothing added yet.", style = Type.rowNote, modifier = Modifier.padding(horizontal = 4.dp))
    } else {
        SetGroup {
            plan.domains.forEachIndexed { i, d ->
                if (i > 0) RowLine()
                Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 6.dp, top = 6.dp, bottom = 6.dp),
                    verticalAlignment = Alignment.CenterVertically) {
                    Text(d, style = Type.rowName.copy(fontFamily = Mono, fontSize = 14.sp),
                        maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                    IconButton(Glyph.x, "Remove $d", { core.removeSplitDomain(d) }, size = 40.dp)
                }
            }
        }
    }
}
