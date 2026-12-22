package com.erelay.relay.ui

import androidx.compose.foundation.background
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.foundation.layout.offset
import com.erelay.relay.data.PROVIDERS
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.erelay.relay.Accounts
import com.erelay.relay.data.Account
import com.erelay.relay.data.PinPlan
import com.erelay.relay.data.PinRun
import com.erelay.relay.data.ProviderCard
import com.erelay.relay.data.RelayCore
import com.erelay.relay.data.Said
import com.erelay.relay.data.TunnelPlan
import com.erelay.relay.ui.theme.Shape
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.launch

private enum class Screen(val title: String, val note: String) {
    MENU("Settings", ""),
    ACCOUNTS("Accounts", "your providers, sign-ins and servers"),
    CONNECTION("Your own server", "your own tunnel, and what it leaves alone"),
    ROUTING("Routing", "split tunnel, always-on, the local network"),
    RELAY("Upstream relay server", "your server between you and the exit"),
    APPS("Apps", ""),
    SITES("Sites", ""),
    SERVERS("Servers", "finding them, pinning them, timing them"),
    SHARE("Share this connection", "Wi-Fi and hotspot, with a password"),
    EXPORT("Export for phones", "up to 12 servers as one sing-box file"),
    MULTI("Multi connection", "several servers at once, each on its own port"),
    LOOK("App", "haptics, tapping the orb, the tile, motion"),
    ABOUT("About", "version, where things are kept"),
}

/**
 * Settings: a menu of four screens, the desktop's, with the panes that only
 * mean something on Windows left out - there is no system proxy to route and
 * no port to listen on, because the tun carries everything.
 */
@Composable
fun Prefs(
    open: Boolean,
    core: RelayCore,
    accounts: List<Account>,
    cards: Map<String, ProviderCard>,
    tunnel: TunnelPlan,
    allowLan: Boolean,
    serverCount: Int,
    countryCount: Int,
    pinPlan: PinPlan,
    pinRun: PinRun,
    deadCount: Int,
    asideCount: Int,
    onClose: () -> Unit,
    onAddAccount: (String) -> Unit,
    onImport: () -> Unit,
    onDrop: () -> Unit,
    notice: String,
    feel: com.erelay.relay.data.Feel,
    onFeel: (com.erelay.relay.data.Feel) -> Unit,
    /** Where to open: "menu", "accounts" or "connection". */
    start: String = "menu",
) {
    var screen by rememberSaveable { mutableStateOf(Screen.MENU) }
    LaunchedEffect(open, start) {
        screen = if (!open) Screen.MENU else when (start) {
            "accounts" -> Screen.ACCOUNTS
            "relay" -> Screen.RELAY
            "servers" -> Screen.SERVERS
            "connection" -> if (com.erelay.relay.data.OWN_SERVER) Screen.CONNECTION else Screen.ROUTING
            else -> Screen.MENU
        }
    }
    LaunchedEffect(open, screen) {
        if (open) {
            core.refreshAccounts()
            if (screen == Screen.SERVERS) core.refreshPinPlan()
        }
    }

    // Accounts opens one provider's page from its list; Back walks out of
    // that before it walks out of Accounts.
    var prov by rememberSaveable { mutableStateOf("") }
    LaunchedEffect(open, screen) { if (!open || screen != Screen.ACCOUNTS) prov = "" }

    Sheet(
        open, "", if (screen == Screen.ACCOUNTS && prov.isNotEmpty()) providerName(prov) else screen.title, onClose,
        onBack = when {
            screen == Screen.MENU -> null
            prov.isNotEmpty() -> ({ prov = "" })
            screen == Screen.APPS || screen == Screen.SITES -> ({ screen = Screen.ROUTING })
            else -> ({ screen = Screen.MENU })
        },
        // The apps are a long list of their own, scrolled lazily.
        scroll = screen != Screen.APPS,
    ) {
        when (screen) {
            Screen.MENU -> Menu(core, cards, accounts, tunnel, serverCount, feel) { screen = it }
            Screen.ACCOUNTS -> if (prov.isEmpty()) {
                AccountsList(core, accounts, cards, onAddAccount) { prov = it }
            } else {
                ProviderPage(core, prov, cards[prov] ?: ProviderCard(), accounts.filter { it.provider == prov },
                    pinRun, onAddAccount, notice)
            }
            Screen.CONNECTION -> Connection(core, tunnel, allowLan)
            Screen.RELAY -> RelayScreen(core, tunnel)
            Screen.ROUTING -> RoutingScreen(core, allowLan, onApps = { screen = Screen.APPS },
                onSites = { screen = Screen.SITES })
            Screen.APPS -> SplitAppsScreen(core)
            Screen.SITES -> SplitSitesScreen(core)
            Screen.SERVERS -> Servers(core, serverCount, countryCount, pinPlan, pinRun,
                deadCount, asideCount, onImport, onDrop)
            Screen.SHARE -> ShareScreen(core)
            Screen.EXPORT -> ExportScreen(core)
            Screen.MULTI -> MultiScreen(core)
            Screen.LOOK -> Look(feel, onFeel)
            Screen.ABOUT -> About(core)
        }
    }
}

/**
 * The settings home, the desktop's: two tiles saying how things stand, then
 * the screens under three captions, each a teal mark, its name, what is in
 * it and - where there is one - a count.
 */
@Composable
private fun Menu(
    core: RelayCore,
    cards: Map<String, ProviderCard>, accounts: List<Account>, tunnel: TunnelPlan, serverCount: Int,
    feel: com.erelay.relay.data.Feel, go: (Screen) -> Unit,
) {
    val ready = PROVIDERS.count { cards[it]?.usable == true }
    Row(Modifier.fillMaxWidth().padding(top = 2.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        StatTile("ACCOUNTS", if (ready > 0) "$ready ready" else "none ready", ready > 0, Modifier.weight(1f))
        val split by core.split.collectAsStateWithLifecycle()
        StatTile("ROUTING", when (split.mode) {
            com.erelay.relay.data.SplitMode.OFF -> "Everything"
            com.erelay.relay.data.SplitMode.BYPASS -> "Split: except"
            com.erelay.relay.data.SplitMode.ONLY -> "Split: only"
        }, true, Modifier.weight(1f))
    }
    SetCap("Connection")
    SetGroup {
        SRow(Screen.ACCOUNTS.title, "Surfshark, Windscribe, NordVPN and Firefox VPN", Glyph.user,
            tag = if (accounts.isNotEmpty()) "${accounts.size}" else null, tagTeal = true) { go(Screen.ACCOUNTS) }
        RowLine()
        SRow(Screen.ROUTING.title, Screen.ROUTING.note, Glyph.route) { go(Screen.ROUTING) }
        RowLine()
        SRow(Screen.RELAY.title, if (tunnel.ready) tunnel.domain else Screen.RELAY.note, Glyph.tower,
            tag = if (tunnel.ready) "key" else null, tagTeal = true) { go(Screen.RELAY) }
        RowLine()
        if (com.erelay.relay.data.OWN_SERVER) {
            SRow(Screen.CONNECTION.title, "a server of yours, and the way into it", Glyph.tower) {
                go(Screen.CONNECTION)
            }
            RowLine()
        }
        SRow("Share this connection", "Wi-Fi and hotspot, with a password", Glyph.wifi) { go(Screen.SHARE) }
        RowLine()
        PrivacyRows(core)
    }
    SetCap("Servers")
    SetGroup {
        SRow(Screen.SERVERS.title, "folder, pinning and pinging exits", Glyph.mapPin,
            tag = if (serverCount > 0) "$serverCount" else null) { go(Screen.SERVERS) }
        RowLine()
        SRow(Screen.EXPORT.title, "up to 12 servers as one .json", Glyph.phone) { go(Screen.EXPORT) }
        RowLine()
        SRow(Screen.MULTI.title, "several exits at once, a port each", Glyph.network) { go(Screen.MULTI) }
    }
    SetCap("App")
    SetGroup {
        SRow(Screen.LOOK.title, "theme, haptics, the orb, motion", Glyph.layers) { go(Screen.LOOK) }
        RowLine()
        SRow(Screen.ABOUT.title, "version, updates, where things are kept", Glyph.info) { go(Screen.ABOUT) }
    }
}

/**
 * WebRTC leak protection and geo spoof: switches in the Connection group
 * rather than screens of their own. Geo spoof needs Relay picked as the mock
 * location app, which only the person can do in Developer options - so while
 * it is on and that is not done, a row says so and opens the place.
 */
@Composable
private fun PrivacyRows(core: RelayCore) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val guard by core.webrtcGuard.collectAsStateWithLifecycle()
    val geoOn by core.geoSpoof.collectAsStateWithLifecycle()
    var said by remember { mutableStateOf("") }
    var mockOk by remember { mutableStateOf(core.mockLocationAllowed()) }
    // Picked in another app's screen, so asked again until it is.
    LaunchedEffect(geoOn, mockOk) {
        while (geoOn && !mockOk) {
            kotlinx.coroutines.delay(1500)
            mockOk = core.mockLocationAllowed()
        }
    }
    var place by remember { mutableStateOf(com.erelay.relay.RelayVpnService.geoPlace) }
    LaunchedEffect(geoOn) {
        while (geoOn) {
            place = com.erelay.relay.RelayVpnService.geoPlace
            kotlinx.coroutines.delay(2000)
        }
    }

    var zone by remember { mutableStateOf(com.erelay.relay.RelayVpnService.geoZone) }
    var phoneZone by remember { mutableStateOf(java.util.TimeZone.getDefault().id) }
    LaunchedEffect(geoOn) {
        while (geoOn) {
            zone = com.erelay.relay.RelayVpnService.geoZone
            phoneZone = java.util.TimeZone.getDefault().id
            kotlinx.coroutines.delay(2000)
        }
    }

    SRow("Leak protection", "no app's UDP goes around the exit", Glyph.shield,
        end = {
            Toggle(guard, { on ->
                said = if (core.setWebrtcGuard(on)) "Takes effect on the next connect." else ""
            })
        })
    RowLine()
    SRow("Geo spoof", when {
        geoOn && mockOk && place.isNotEmpty() -> "now at $place"
        geoOn && mockOk -> "your position follows the exit while connected"
        else -> "your position follows the exit's IP"
    }, Glyph.globe, end = { Toggle(geoOn, { core.setGeoSpoof(it) }) })
    if (geoOn && !mockOk) {
        RowLine()
        SRow("Pick Relay as the mock location app",
            "Developer options → Select mock location app → Relay", Glyph.mapPin,
            titleColor = Tone.work) {
            try {
                ctx.startActivity(android.content.Intent(
                    android.provider.Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS)
                    .addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
            } catch (e: Exception) {
                said = "Turn on Developer options first: Settings → About phone → tap Build number seven times."
            }
        }
    }
    // Android lets only system apps set the zone, so the one thing Relay can
    // do is say it is wrong and open the screen where the person sets it.
    if (geoOn && zone.isNotEmpty() && !sameZone(zone, phoneZone)) {
        RowLine()
        SRow("Set the time zone to ${zone.substringAfterLast('/').replace('_', ' ')}",
            "still ${phoneZone.substringAfterLast('/').replace('_', ' ')}: turn off automatic time zone, pick $zone",
            Glyph.globe, titleColor = Tone.work) {
            try {
                ctx.startActivity(android.content.Intent(android.provider.Settings.ACTION_DATE_SETTINGS)
                    .addFlags(android.content.Intent.FLAG_ACTIVITY_NEW_TASK))
            } catch (e: Exception) {
                said = "Open Settings → System → Date & time."
            }
        }
    }
    if (said.isNotEmpty()) {
        Text(said, style = Type.rowNote, modifier = Modifier.padding(start = 46.dp, end = 14.dp, bottom = 10.dp))
    }
}

/** Two zone names for the same clock now - Europe/Berlin and Europe/Rome are, and a page cannot tell them apart. */
private fun sameZone(a: String, b: String): Boolean {
    if (a == b) return true
    val now = System.currentTimeMillis()
    val za = java.util.TimeZone.getTimeZone(a)
    val zb = java.util.TimeZone.getTimeZone(b)
    return za.id != "GMT" && za.getOffset(now) == zb.getOffset(now) && za.rawOffset == zb.rawOffset
}

/** `.setstat__cell`: a caption over a value, with a dot that is teal when it is good. */
@Composable
private fun StatTile(cap: String, value: String, on: Boolean, modifier: Modifier) {
    Column(modifier.clip(RoundedCornerShape(12.dp)).background(Tone.card).padding(horizontal = 14.dp, vertical = 11.dp)) {
        Text(cap, style = Type.cap.copy(fontSize = 10.5.sp))
        Spacer(Modifier.height(3.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(8.dp).clip(CircleShape).background(if (on) Tone.teal else Color(0xFF5C616B)))
            Spacer(Modifier.width(8.dp))
            Text(value, style = Type.rowName.copy(fontSize = 15.5.sp, fontWeight = FontWeight.W700), maxLines = 1,
                overflow = TextOverflow.Ellipsis)
        }
    }
}

// -- accounts -----------------------------------------------------------------

/** A provider's mark on its own colour, as the desktop's `.prov__badge` draws it. */
@Composable
private fun ProviderBadge(provider: String, size: androidx.compose.ui.unit.Dp) = BrandTile(provider, size)

private fun providerLine(card: ProviderCard, accounts: List<Account>): String {
    val who = accounts.firstOrNull { it.active }?.let { it.label.ifEmpty { it.username } }
        ?: when (accounts.size) { 0 -> "no account"; 1 -> "1 account"; else -> "${accounts.size} accounts" }
    val servers = when {
        card.servers > 0 -> "${card.servers} exits pinned"
        card.waiting > 0 -> "${card.waiting} waiting to be pinned"
        else -> "no servers yet"
    }
    return "$who · $servers"
}

/**
 * Accounts, the desktop's way: the providers as rows, each opening a page of
 * its own with its accounts, how far along it is and what to do next.
 */
@Composable
private fun AccountsList(
    core: RelayCore, accounts: List<Account>, cards: Map<String, ProviderCard>,
    onAddAccount: (String) -> Unit, open: (String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    val on by core.providersOn.collectAsStateWithLifecycle()
    var said by remember { mutableStateOf<Said?>(null) }
    var busy by remember { mutableStateOf("") }
    fun act(provider: String, action: String) {
        if (busy.isNotEmpty()) return
        busy = "$provider:$action"
        said = null
        scope.launch {
            said = when (action) {
                "servers" -> when (provider) {
                    Accounts.NORDVPN -> core.nordServers()
                    Accounts.FIREFOX -> core.firefoxServers()
                    else -> core.quickServers(provider)
                }
                "refresh" -> core.windscribeRefresh()
                else -> null
            }
            busy = ""
        }
    }

    SetCap("Your accounts")
    // The desktop's list: a card per provider with its mark hung off the left
    // edge and the one step to take at the bottom - and a switch where the
    // desktop has a tick, for whether exits are drawn from it at all.
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(Tone.card)
            .border(1.dp, Tone.line, RoundedCornerShape(16.dp)).padding(14.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text("CONNECT THROUGH", style = Type.cap, modifier = Modifier.padding(start = 2.dp, top = 2.dp))
        // Only the providers there is an account for: one with none has
        // nothing to switch on, and Add account below is how it joins.
        PROVIDERS.filter { p -> accounts.any { it.provider == p } }.forEach { p ->
            val card = cards[p] ?: ProviderCard()
            ProviderTile(
                provider = p, line = providerLine(card, accounts.filter { it.provider == p }),
                on = on[p] ?: true,
                servers = when {
                    busy == "$p:servers" -> "Downloading…"
                    card.servers == 0 && card.waiting == 0 -> "Get servers"
                    else -> "Update servers"
                },
                refreshing = busy == "$p:refresh",
                canRefresh = p == Accounts.WINDSCRIBE && card.account,
                onOpen = { open(p) },
                onToggle = { want -> scope.launch { said = core.setProviderOn(p, want) } },
                onServers = { act(p, "servers") },
                onRefresh = { act(p, "refresh") },
            )
        }
        AddTile { onAddAccount("") }
    }
    said?.let { SaidLine(it.text, bad = !it.ok) }
    Text("Any one is enough to connect. With more than one on, the location list offers every exit of them.",
        style = Type.rowNote, modifier = Modifier.padding(horizontal = 4.dp, vertical = 10.dp))
}

/**
 * One provider in Connect through: `.prov` on the desktop. Its mark large and
 * cut by the card's left edge, the name and how it stands, Update servers,
 * and the switch in the corner. Windscribe's refresh sits bottom right.
 */
@Composable
private fun ProviderTile(
    provider: String, line: String, on: Boolean, servers: String, refreshing: Boolean,
    canRefresh: Boolean, onOpen: () -> Unit, onToggle: (Boolean) -> Unit,
    onServers: () -> Unit, onRefresh: () -> Unit,
) {
    val shape = RoundedCornerShape(16.dp)
    Box(
        Modifier.fillMaxWidth().clip(shape)
            .background(Tone.card2)
            .border(1.dp, if (on) Tone.teal.copy(alpha = 0.75f) else Tone.border, shape)
            .press(shape = shape, onClick = onOpen),
    ) {
        // The mark, cut by the edge as the desktop's is - in the company's own
        // colour, full when it is on and faint when it is not.
        Icon(brandMark(provider), null,
            Modifier.align(Alignment.CenterStart).offset(x = (-30).dp).size(112.dp),
            tint = brandColor(provider).copy(alpha = if (on) 0.95f else 0.3f))
        Column(Modifier.fillMaxWidth().padding(start = 96.dp, end = 14.dp, top = 16.dp, bottom = 16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(providerName(provider), style = Type.title.copy(fontSize = 18.sp,
                    color = if (on) Tone.text else Tone.textMuted), modifier = Modifier.weight(1f))
                Toggle(on, onToggle)
            }
            Text(if (on) line else "off · $line", style = Type.rowNote, maxLines = 1,
                overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(top = 2.dp, end = 50.dp))
            Spacer(Modifier.height(12.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Btn(servers, onServers, enabled = !servers.endsWith("…"))
                Spacer(Modifier.weight(1f))
                if (canRefresh) {
                    // Windscribe's proxy credential, fetched again with the
                    // session already held: no puzzle.
                    Box(
                        Modifier.size(36.dp).press(shape = CircleShape, sink = true, onClick = onRefresh),
                        contentAlignment = Alignment.Center,
                    ) {
                        Icon(Glyph.refresh, "Refresh the Windscribe credential", Modifier.size(20.dp),
                            tint = if (refreshing) Tone.teal else Tone.textMuted)
                    }
                }
            }
        }
    }
}

/** `+ Add account`, on a dashed outline: the desktop's last tile in the list. */
@Composable
private fun AddTile(onClick: () -> Unit) {
    val dash = Tone.border
    Row(
        Modifier.fillMaxWidth().height(60.dp).clip(RoundedCornerShape(16.dp))
            .press(shape = RoundedCornerShape(16.dp), onClick = onClick)
            .drawBehind {
                drawRoundRect(dash, cornerRadius = androidx.compose.ui.geometry.CornerRadius(16.dp.toPx()),
                    style = androidx.compose.ui.graphics.drawscope.Stroke(1.dp.toPx(),
                        pathEffect = androidx.compose.ui.graphics.PathEffect.dashPathEffect(
                            floatArrayOf(6.dp.toPx(), 5.dp.toPx()))))
            }
            .padding(horizontal = 22.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(Glyph.plus, null, Modifier.size(22.dp), tint = Tone.textMuted)
        Spacer(Modifier.width(20.dp))
        Text("Add account", style = Type.rowName.copy(fontSize = 17.sp, color = Tone.textMuted))
    }
}

/** Most addresses a Surfshark name is pinned to from its page (the desktop's PER_HOST_MAX). */
private const val SS_PER_MAX = 10

/**
 * One provider's page: its mark and how it stands, the three steps, its
 * accounts with Add another, and the servers - get them, pin them.
 */
@Composable
private fun ProviderPage(
    core: RelayCore, provider: String, card: ProviderCard, accounts: List<Account>, run: PinRun,
    onAddAccount: (String) -> Unit, notice: String,
) {
    val scope = rememberCoroutineScope()
    var said by remember { mutableStateOf<Said?>(null) }
    var busy by remember { mutableStateOf("") }
    val providersOn by core.providersOn.collectAsStateWithLifecycle()
    val failover by core.failover.collectAsStateWithLifecycle()
    val name = providerName(provider)
    val brand = brandColor(provider)
    fun act(action: String) {
        busy = action
        said = null
        scope.launch {
            said = when (action) {
                "servers" -> when (provider) {
                    Accounts.NORDVPN -> core.nordServers()
                    Accounts.FIREFOX -> core.firefoxServers()
                    else -> core.quickServers(provider)
                }
                "pin" -> core.pinFor(provider).let { if (it.ok) core.startPin().takeIf { s -> !s.ok } else it }
                "pin-direct" -> core.pinFor(provider).let {
                    if (it.ok) core.startPin("direct").takeIf { s -> !s.ok } else it
                }
                "refresh" -> core.windscribeRefresh()
                else -> null
            }
            busy = ""
        }
    }

    // the head: the mark big, the name, how it stands
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(Tone.card).padding(16.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        ProviderBadge(provider, 56.dp)
        Spacer(Modifier.width(16.dp))
        Column(Modifier.weight(1f)) {
            Text(name, style = Type.title.copy(fontSize = 19.sp))
            Text(providerLine(card, accounts), style = Type.rowNote, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        Spacer(Modifier.width(8.dp))
        Tag(if (card.usable) "ready" else "set up", teal = card.usable)
        Spacer(Modifier.width(10.dp))
        // Whether exits are drawn from it at all - the same switch as its
        // card in the list.
        Toggle(providersOn[provider] ?: true, { want ->
            scope.launch { said = core.setProviderOn(provider, want) }
        })
    }
    Spacer(Modifier.height(8.dp))
    Steps(card)
    if (notice.isNotEmpty()) SaidLine(notice)

    SetCap("Accounts")
    SetGroup {
        accounts.forEachIndexed { i, a ->
            if (i > 0) RowLine()
            AccountLine(a, brand,
                onUse = { scope.launch { said = core.useAccount(a.id) } },
                onRemove = { scope.launch { said = core.removeAccount(a.id) } })
        }
        if (accounts.isNotEmpty()) RowLine()
        Row(
            Modifier.fillMaxWidth().press { onAddAccount(provider) }.padding(horizontal = 14.dp, vertical = 15.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(Glyph.plus, null, Modifier.size(20.dp), tint = Tone.teal)
            Spacer(Modifier.width(14.dp))
            Text(if (accounts.isEmpty()) "Add a $name account" else "Add another account",
                style = Type.rowName.copy(color = Tone.teal))
        }
    }

    // When every exit turns the account in use away, the next one of this
    // provider is put in use and the same pick connected again.
    Spacer(Modifier.height(10.dp))
    SetGroup {
        SRow("Try the next account", "when this one is turned away", Glyph.swap,
            end = { Toggle(failover[provider] ?: true, { core.setFailover(provider, it) }) })
    }

    SetCap("Servers")
    SetGroup {
        SRow(if (card.servers == 0 && card.waiting == 0) "Get servers" else "Update servers",
            when {
                busy != "servers" -> if (provider == Accounts.NORDVPN || provider == Accounts.FIREFOX)
                    "download the newest list" else "download the newest list, pinned as it comes"
                run.running -> "pinning ${run.done} of ${run.total}…"
                else -> "downloading the list…"
            }, Glyph.refresh,
            onClick = { if (busy.isEmpty()) act("servers") })
        // How many addresses each Surfshark name is pinned to: its names
        // answer two a lookup, and more come from asking as other regions.
        if (provider == Accounts.SURFSHARK) {
            val plan by core.pinPlan.collectAsStateWithLifecycle()
            RowLine()
            SRow("Addresses per server",
                "${plan.maxIps} per server - the next update adds the rest", Glyph.pin,
                end = { Stepper(plan.maxIps.coerceIn(1, SS_PER_MAX), enabled = !run.running, onChange = {
                    scope.launch { core.setPinRoute(maxIps = it.coerceIn(1, SS_PER_MAX)) }
                }) })
        }
        // How many of each city NordVPN lists are kept: any number, or all.
        if (provider == Accounts.NORDVPN) {
            val per by core.nordPerCity.collectAsStateWithLifecycle()
            RowLine()
            SRow("Servers per city",
                if (per == 0) "every server NordVPN lists - the next update brings them"
                else "the $per least loaded in each city - the next update applies it",
                Glyph.layers,
                end = { Stepper(per.coerceAtLeast(1), enabled = per != 0, onChange = { core.setNordPerCity(it) }) })
            RowLine()
            SRow("Every server in each city", "about 5,100 in all", Glyph.globe,
                end = { Toggle(per == 0, { on -> core.setNordPerCity(if (on) 0 else 10) }) })
        }
        // NordVPN's list carries each server's own address, so its configs are
        // written already pinned - there is no separate pin step for it.
        if (provider == Accounts.FIREFOX) {
            RowLine()
            SRow("What Firefox VPN carries", "web ports only (80, 443, 8080, 8443); 50 GB a month " +
                "on each Firefox account", Glyph.shield)
        }
        // Mozilla's names are Fastly's own, with one address each, so its
        // configs are written pinned as well.
        // Get servers pins as it fetches now, as NordVPN's do; this is only
        // for configs still waiting, from an import or a run that stopped.
        if (provider != Accounts.NORDVPN && provider != Accounts.FIREFOX && card.waiting > 0) {
            RowLine()
            SRow("Pin servers",
                when {
                    busy == "pin" -> "starting…"
                    card.waiting > 0 -> "${card.waiting} waiting to be pinned"
                    card.servers > 0 -> "${card.servers} pinned, none waiting"
                    else -> "get the list first"
                }, Glyph.pin, iconTint = if (card.waiting > 0) Tone.teal else Tone.textOff,
                onClick = if (card.waiting > 0 && busy.isEmpty()) ({ act("pin") }) else null)
        }
        // Windscribe only: its proxy credential goes stale now and then, and
        // this fetches another with the session already held - no puzzle.
        if (provider == Accounts.WINDSCRIBE && card.account) {
            RowLine()
            SRow("Refresh the proxy password", if (busy == "refresh") "asking Windscribe…"
                else "when its exits start turning the login away", Glyph.key,
                onClick = { if (busy.isEmpty()) act("refresh") })
        }
    }

    if (run.running || run.finished.isNotEmpty()) Pane { PinRunView(run) { core.cancelPin() } }
    said?.let {
        if (it.code == Said.NO_TUNNEL) NoTunnelAsk(onDirect = { act("pin-direct") }, onRetry = { act("pin") })
        else SaidLine(it.text, bad = !it.ok)
    }
}

/**
 * A pin set to go through the tunnel, with no tunnel up: the question, in
 * place, rather than a dead end - pin directly this once, or try again.
 */
@Composable
private fun NoTunnelAsk(onDirect: () -> Unit, onRetry: () -> Unit) {
    val shape = RoundedCornerShape(12.dp)
    Column(
        Modifier.fillMaxWidth().padding(top = 8.dp)
            .clip(shape)
            .background(Tone.work.copy(alpha = 0.08f))
            .border(1.dp, Tone.work.copy(alpha = 0.28f), shape)
            .padding(horizontal = 14.dp, vertical = 12.dp),
    ) {
        Text("TUNNEL NOT UP", style = Type.cap.copy(color = Tone.work))
        Spacer(Modifier.height(4.dp))
        Text("Pinning is set to go through the tunnel, and no tunnel is up. Pin directly instead?",
            style = Type.small.copy(color = Tone.text))
        Text("Just this once. The setting stays as it is.", style = Type.small.copy(color = Tone.textMuted),
            modifier = Modifier.padding(top = 2.dp))
        Row(Modifier.padding(top = 10.dp), verticalAlignment = Alignment.CenterVertically) {
            Btn("Pin directly", onDirect, strong = true)
            Spacer(Modifier.width(14.dp))
            Text("Retry", style = Type.small.copy(color = Tone.textMuted, fontWeight = FontWeight.W600),
                modifier = Modifier.clip(RoundedCornerShape(8.dp)).tap(onClick = onRetry)
                    .padding(horizontal = 8.dp, vertical = 10.dp))
        }
    }
}

/** Account, servers, pinned: check circles joined by a line, in a card of their own. */
@Composable
private fun Steps(card: ProviderCard) {
    val steps = listOf(
        "Account" to card.account,
        "Servers" to (card.servers > 0 || card.waiting > 0),
        "Pinned" to (card.servers > 0),
    )
    Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(Tone.card)
        .padding(horizontal = 14.dp, vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
        steps.forEachIndexed { i, (word, done) ->
            if (i > 0) Box(Modifier.weight(1f).padding(horizontal = 8.dp).height(2.dp).clip(CircleShape)
                .background(if (done) Tone.teal.copy(alpha = 0.6f) else Tone.line))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier.size(22.dp).clip(CircleShape)
                        .background(if (done) Tone.teal else Color.Transparent)
                        .border(1.5.dp, if (done) Tone.teal else Tone.border, CircleShape),
                    contentAlignment = Alignment.Center,
                ) {
                    if (done) Icon(Glyph.check, null, Modifier.size(13.dp), tint = Tone.tealInk)
                    else Text("${i + 1}", style = Type.eyebrow.copy(color = Tone.textOff))
                }
                Spacer(Modifier.width(8.dp))
                Text(word, style = Type.body.copy(fontSize = 14.sp, color = if (done) Tone.text else Tone.textOff))
            }
        }
    }
}

/**
 * One account: an initial, its name and state, and Use. Remove asks once
 * more in place, because it cannot be undone and the button is a thumb's
 * width from Use.
 */
@Composable
private fun AccountLine(a: Account, brand: Color, onUse: () -> Unit, onRemove: () -> Unit) {
    var sure by remember(a.id) { mutableStateOf(false) }
    val title = a.label.ifEmpty { a.username }
    Row(Modifier.fillMaxWidth().padding(start = 14.dp, end = 10.dp, top = 12.dp, bottom = 12.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box(
            Modifier.size(40.dp).clip(CircleShape).background(brand.copy(alpha = if (a.active) 0.2f else 0.1f)),
            contentAlignment = Alignment.Center,
        ) {
            Text(title.take(1).uppercase().ifEmpty { "?" },
                style = Type.strong.copy(fontSize = 15.sp, color = brand))
        }
        Spacer(Modifier.width(14.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = Type.rowName.copy(fontWeight = FontWeight.W500), maxLines = 1,
                overflow = TextOverflow.Ellipsis)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(6.dp).clip(CircleShape).background(when {
                    a.limit.isNotEmpty() -> Tone.fail
                    a.signedIn -> Tone.teal
                    else -> Tone.work
                }))
                Spacer(Modifier.width(6.dp))
                // "Free · 3.2 of 10 GB used" or "Pro" for Windscribe: which
                // server list it gets, and how much of a free month is gone.
                Text(listOfNotNull(a.username.takeIf { a.label.isNotEmpty() },
                    a.usage.takeIf { it.isNotEmpty() },
                    when {
                        a.usage.isNotEmpty() -> null
                        a.signedIn -> "signed in"
                        else -> "not signed in"
                    }).joinToString(" · "),
                    style = Type.rowNote, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            // Past its allowance: every server turns it away, and only
            // Windscribe can say why - so it is said here, before Connect.
            if (a.limit.isNotEmpty()) {
                Text(a.limit, style = Type.rowNote.copy(color = Tone.fail),
                    modifier = Modifier.padding(top = 2.dp))
            }
        }
        when {
            sure -> {
                Btn("Remove", onRemove, danger = true)
                Spacer(Modifier.width(6.dp))
                SquareX("Keep it") { sure = false }
            }
            else -> {
                if (a.active) Tag("in use", teal = true) else Btn("Use", onUse)
                Spacer(Modifier.width(6.dp))
                SquareX("Remove $title") { sure = true }
            }
        }
    }
}

/** The x in a small square at the end of an account's row. */
@Composable
private fun SquareX(label: String, onClick: () -> Unit) {
    Box(
        Modifier.size(36.dp).press(shape = RoundedCornerShape(9.dp), sink = true, onClick = onClick)
            .clip(RoundedCornerShape(9.dp)).background(Tone.card2),
        contentAlignment = Alignment.Center,
    ) { Icon(Glyph.x, label, Modifier.size(15.dp), tint = Tone.textMuted) }
}

/** A pin run as it goes: a bar, the counts, the last address, and Stop. */
@Composable
private fun PinRunView(run: PinRun, onStop: () -> Unit) {
    if (run.running) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Pinning", style = Type.strong.copy(fontSize = 14.sp), modifier = Modifier.weight(1f))
            Btn("Stop", onStop, danger = true)
        }
        Spacer(Modifier.height(8.dp))
        Progress(run.done, run.total)
        Text("${run.done} of ${run.total} · ${run.reachable} answering · ${run.unreachable} not" +
            if (run.forged > 0) " · ${run.forged} forged answers seen" else "",
            style = Type.mono, modifier = Modifier.padding(top = 6.dp))
        if (run.last.isNotEmpty()) Text(run.last, style = Type.mono.copy(color = Tone.textMuted),
            maxLines = 1, overflow = TextOverflow.Ellipsis)
    } else {
        SaidLine(run.finished, modifier = Modifier.padding(bottom = 2.dp))
    }
}

// -- connection -----------------------------------------------------------------

@Composable
private fun Connection(core: RelayCore, tunnel: TunnelPlan, allowLan: Boolean) {
    val scope = rememberCoroutineScope()
    var lanSaid by remember { mutableStateOf("") }

    SetCap("This phone")
    SetGroup {
        SRow("Reach the local network", "printer, router, NAS and adb stay reachable", Glyph.wifi,
            end = {
                Toggle(allowLan, { on ->
                    val up = core.setAllowLan(on)
                    lanSaid = if (up) "Takes effect on the next connect." else ""
                })
            })
        RowLine()
        AlwaysOnRow()
    }
    SaidLine(lanSaid, modifier = Modifier.padding(horizontal = 4.dp))

    SetCap("Your own server")

    var domain by remember(tunnel.domain) { mutableStateOf(tunnel.domain) }
    var password by remember { mutableStateOf("") }
    var api by remember { mutableStateOf("") }
    var said by remember { mutableStateOf<Said?>(null) }
    var busy by remember { mutableStateOf(false) }

    Pane(icon = Glyph.tower, title = "Your own tunnel",
        help = "A server of your own, by its IP address - or a domain, behind Cloudflare or " +
            "not. Type the address and copy the install command: it carries passwords this " +
            "app made, so once it has run on the server there is only Test left to press. " +
            "The tunnel password opens the tunnel; the API password is how server + exit " +
            "tells the server which location to leave by.",
        pill = when {
            busy -> "asking"
            tunnel.ready -> "ready"
            else -> "not set"
        }, pillGood = tunnel.ready) {
        Field(domain, { domain = it }, "Server IP or domain", mono = true)
        Spacer(Modifier.height(8.dp))
        Field(password, { password = it },
            if (tunnel.hasPassword) "Tunnel password (saved)" else "Tunnel password (made for you)", secret = true)
        Spacer(Modifier.height(8.dp))
        Field(api, { api = it },
            if (tunnel.hasApiPassword) "API password (saved)" else "API password (made for you)", secret = true)
        ButtonRow {
            Btn("Save", {
                core.saveTunnel(domain, password, api)
                password = ""
                api = ""
                said = Said(true, "Saved.")
            }, strong = true)
            Btn(if (busy) "Testing…" else "Test", {
                busy = true
                said = null
                scope.launch { said = core.testTunnel(); busy = false }
            }, enabled = !busy && tunnel.ready)
        }
        // An address has no other way in: it is not behind Cloudflare.
        if (!tunnel.isAddress) ButtonRow {
            Btn("Find another way in", {
                busy = true
                said = null
                scope.launch { said = core.rescanEdges(); busy = false }
            }, enabled = !busy && tunnel.domain.isNotEmpty(), icon = Glyph.refresh)
        }
        if (tunnel.pin.isNotEmpty()) {
            Text("Certificate: sha256 ${tunnel.pin.take(16)}…", style = Type.mono,
                modifier = Modifier.padding(top = 10.dp))
        }
        if (tunnel.edges.isNotEmpty() && !tunnel.isAddress) {
            Text("Way in: ${tunnel.edges[0]}" + if (tunnel.edges.size > 1) "  (+${tunnel.edges.size - 1})" else "",
                style = Type.mono, modifier = Modifier.padding(top = 10.dp))
        }
        said?.let { SaidLine(it.text, bad = !it.ok) }

        Spacer(Modifier.height(12.dp))
        Divider()
        Spacer(Modifier.height(12.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Setting up the server", style = Type.strong.copy(fontSize = 14.sp))
            InfoTip("Paste these into an SSH session on the server, as root. Install sets up " +
                "everything in one go, with this app's passwords - run it again any time to " +
                "repair or update. Status shows what is running; Uninstall takes the tunnel " +
                "off and leaves everything else on the server alone.")
        }
        ButtonRow {
            Btn("Copy the install command", {
                val cmd = core.installCommand(domain)
                said = when {
                    domain.isBlank() -> Said(false, "Type the server's IP or domain first.")
                    cmd == null -> Said(false, "The installer is missing from this build.")
                    else -> { core.copy(cmd); Said(true, "Copied. Paste it on the server, then press Test.") }
                }
            }, strong = !tunnel.ready, icon = Glyph.copy)
        }
        ButtonRow {
            Btn("Copy status", { core.copy(core.statusCommand()); said = Said(true, "Copied the status command.") },
                icon = Glyph.copy)
            Btn("Copy uninstall", { core.copy(core.uninstallCommand()); said = Said(true, "Copied the uninstall command.") },
                icon = Glyph.copy, danger = true)
        }
    }
}

// -- servers ---------------------------------------------------------------------

@Composable
private fun Servers(
    core: RelayCore, serverCount: Int, countryCount: Int, plan: PinPlan, run: PinRun,
    deadCount: Int, asideCount: Int, onImport: () -> Unit, onDrop: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var said by remember { mutableStateOf<Said?>(null) }

    Pane(icon = Glyph.folder, title = "Server folder", pill = "$serverCount · $countryCount countries",
        pillGood = serverCount > 0,
        help = "Configs pinned to real addresses live here, in the app's own folder. Import a " +
            "folder of .ovpn files from the phone - they are copied in - or get them from a " +
            "provider under Accounts.") {
        Text(core.dataFolder, style = Type.mono, maxLines = 2, overflow = TextOverflow.Ellipsis)
        ButtonRow { Btn("Import a folder…", onImport, icon = Glyph.folder) }
    }

    Pane(icon = Glyph.pin, title = "Pin to real addresses",
        pill = when {
            run.running -> "pinning"
            plan.total > 0 -> "${plan.total} waiting"
            else -> null
        }, pillGood = run.running || plan.total > 0,
        help = "A downloaded config names a host, and on this line the resolver answers for " +
            "that host with a forged address. Pinning resolves each one over DNS-over-HTTPS " +
            "and writes the real address in. Direct asks from here; Through the tunnel asks " +
            "from wherever the tunnel comes out.") {
        Segment(listOf("direct", "proxy"), plan.route.ifEmpty { "direct" },
            { if (it == "direct") "Direct" else "Through the tunnel" },
            { r -> scope.launch { core.setPinRoute(route = r) } }, enabled = !run.running)
        Spacer(Modifier.height(12.dp))
        Row(verticalAlignment = Alignment.CenterVertically) {
            Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically) {
                Text("Addresses per host", style = Type.body.copy(color = Tone.text),
                    modifier = Modifier.weight(1f, fill = false))
                InfoTip("A host can answer at several addresses. Each one becomes its own config, " +
                    "so more here means more exits to race and a longer pin.")
            }
            IconButton(Glyph.minus, "Fewer", { scope.launch { core.setPinRoute(maxIps = plan.maxIps - 1) } },
                size = 34.dp, enabled = !run.running && plan.maxIps > 1)
            Text(plan.maxIps.toString(), style = Type.mono.copy(color = Tone.text, fontSize = 14.sp),
                modifier = Modifier.padding(horizontal = 8.dp))
            IconButton(Glyph.plus, "More", { scope.launch { core.setPinRoute(maxIps = plan.maxIps + 1) } },
                size = 34.dp, enabled = !run.running && plan.maxIps < 32)
        }
        Spacer(Modifier.height(8.dp))
        ToggleRow("Check each address answers",
            "Before writing a config, ask its address whether it takes a connection, and " +
                "leave out the ones that do not. Slower, and the folder only holds exits that " +
                "were alive when pinned.", plan.test) { on ->
            scope.launch { core.setPinRoute(test = on) }
        }
        val noTunnel = plan.blockers.any { it.kind == "no-proxy" }
        for (b in plan.blockers) if (b.kind != "no-proxy") SaidLine(b.say, bad = true)
        if (noTunnel && !run.running && plan.total > 0 && plan.blockers.size == 1) {
            NoTunnelAsk(onDirect = { said = core.startPin("direct").takeIf { !it.ok } },
                onRetry = { scope.launch { core.refreshPinPlan() } })
        } else if (noTunnel) SaidLine(plan.blockers.first { it.kind == "no-proxy" }.say, bad = true)
        if (plan.total > 0 && !run.running) {
            Text("${plan.total} to pin from ${plan.folder.substringAfterLast('/')}" +
                if (plan.minutes > 0) ", about ${plan.minutes} min" else "", style = Type.small,
                modifier = Modifier.padding(top = 8.dp))
        }
        if (run.running) {
            Spacer(Modifier.height(10.dp))
            Progress(run.done, run.total)
            Text("${run.done} of ${run.total} · ${run.reachable} answering · ${run.unreachable} not" +
                if (run.forged > 0) " · ${run.forged} forged answers seen" else "",
                style = Type.mono, modifier = Modifier.padding(top = 6.dp))
            if (run.last.isNotEmpty()) Text(run.last, style = Type.mono.copy(color = Tone.textMuted),
                maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        if (!run.running && run.finished.isNotEmpty()) SaidLine(run.finished)
        ButtonRow {
            if (run.running) Btn("Stop", { core.cancelPin() }, danger = true)
            else Btn("Pin them", {
                said = core.startPin().takeIf { !it.ok }
            }, strong = true, enabled = plan.total > 0 && plan.blockers.isEmpty())
        }
        said?.let { SaidLine(it.text, bad = !it.ok) }
    }

    Pane(icon = Glyph.archive, title = "Exits that stopped answering",
        pill = if (deadCount > 0) "$deadCount" else null, pillGood = false,
        help = "Exits that refused or timed out the last time the bolt on a country tested " +
            "them. Setting them aside keeps the race off them; they can be put back.") {
        Text(when {
            deadCount > 0 -> "$deadCount to set aside."
            asideCount > 0 -> "$asideCount set aside earlier."
            else -> "None."
        }, style = Type.small)
        if (deadCount > 0 || asideCount > 0) ButtonRow { Btn("Review them", onDrop) }
    }

}

@Composable
private fun Progress(done: Int, total: Int) {
    Box(Modifier.fillMaxWidth().height(4.dp).clip(CircleShape).background(Tone.control)) {
        Box(Modifier.fillMaxWidth(if (total > 0) (done.toFloat() / total).coerceIn(0.02f, 1f) else 0.02f)
            .height(4.dp).background(Tone.ok))
    }
}

// -- look and feel ----------------------------------------------------------------

@Composable
private fun Look(feel: com.erelay.relay.data.Feel, onFeel: (com.erelay.relay.data.Feel) -> Unit) {
    // Theme and orb colours were here. They are gone from the screen, as on
    // the desktop; whatever was chosen before still applies.
    Pane(icon = Glyph.activity, title = "Touch") {
        ToggleRow("Haptic feedback",
            "A light tick under each press, and a buzz when the tunnel comes up or fails.",
            feel.haptics) { onFeel(feel.copy(haptics = it)) }
        Spacer(Modifier.height(8.dp))
        ToggleRow("Tap the orb",
            "The sphere works like the Connect button: tap to connect, tap again to " +
                "disconnect. Hold it while connected to reconnect through a fresh exit. Only " +
                "the sphere itself, not the space around it.",
            feel.orbTap) { onFeel(feel.copy(orbTap = it)) }
    }

    if (android.os.Build.VERSION.SDK_INT >= 33) {
        val context = androidx.compose.ui.platform.LocalContext.current
        var tileSaid by remember { mutableStateOf("") }
        Pane(icon = Glyph.bolt, title = "Quick settings",
            help = "Relay as a tile in the panel you pull down from the top of the screen: " +
                "one press connects to your last pick, another disconnects. Long-press the " +
                "tile to open the app.") {
            ButtonRow {
                Btn("Add the Relay tile", {
                    val bar = context.getSystemService(android.app.StatusBarManager::class.java)
                    bar?.requestAddTileService(
                        android.content.ComponentName(context, com.erelay.relay.RelayTile::class.java),
                        "Relay",
                        android.graphics.drawable.Icon.createWithResource(context, com.erelay.relay.R.drawable.ic_relay),
                        context.mainExecutor,
                    ) { result ->
                        tileSaid = when (result) {
                            android.app.StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ADDED -> "Added."
                            android.app.StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_ALREADY_ADDED -> "It is already there."
                            android.app.StatusBarManager.TILE_ADD_REQUEST_RESULT_TILE_NOT_ADDED -> ""
                            else -> "This phone did not offer to add it. Edit the quick-settings panel and drag Relay in."
                        }
                    }
                }, icon = Glyph.plus)
            }
            SaidLine(tileSaid)
        }
    }

    Pane(icon = Glyph.gauge, title = "Motion") {
        ToggleRow("Animate the orb",
            "Off draws it once and leaves it still - less for the GPU to do. It still " +
                "changes colour with the connection.",
            feel.orbMotion) { onFeel(feel.copy(orbMotion = it)) }
        Spacer(Modifier.height(8.dp))
        ToggleRow("Show the traffic meter",
            "The live wave of what is going up and down while connected.",
            feel.meter) { onFeel(feel.copy(meter = it)) }
    }
}

/** One theme as a little picture of itself: its page, a card on it, its light. */
@Composable
private fun Swatch(
    p: com.erelay.relay.ui.theme.Palette, on: Boolean, modifier: Modifier, onPick: () -> Unit,
) {
    Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
        Box(
            Modifier
                .fillMaxWidth()
                .height(64.dp)
                .press(shape = RoundedCornerShape(12.dp), sink = true,
                    feel = HapticFeedbackType.SegmentTick, onClick = onPick)
                .clip(RoundedCornerShape(12.dp))
                .background(p.bg)
                .background(Brush.radialGradient(
                    listOf(p.glow.copy(alpha = (p.glow.alpha * 3f).coerceAtMost(1f)), Color.Transparent),
                    center = Offset(80f, 0f), radius = 160f))
                .border(if (on) 2.dp else 1.dp, if (on) Tone.ok else Tone.border, RoundedCornerShape(12.dp))
                .padding(8.dp),
            contentAlignment = Alignment.BottomCenter,
        ) {
            Box(Modifier.fillMaxWidth().height(18.dp).clip(RoundedCornerShape(5.dp)).background(p.surface)
                .border(1.dp, Tone.divider, RoundedCornerShape(5.dp)))
        }
        Spacer(Modifier.height(6.dp))
        Text(p.label, style = Type.small.copy(color = if (on) Tone.text else Tone.textMuted,
            fontWeight = if (on) FontWeight.W600 else FontWeight.W400), maxLines = 1,
            overflow = TextOverflow.Ellipsis)
    }
}

// -- about -----------------------------------------------------------------------

@Composable
private fun About(core: RelayCore) {
    Pane(icon = Glyph.info, title = "Relay for Android",
        help = "Accounts are kept with a key the Android keystore holds; configs, pins and " +
            "test results are plain files in the data folder.") {
        Line("Version", core.appVersion)
        Line("Core", core.version)
        Line("Data", core.dataFolder)
    }

    // Asked only when pressed: nothing here runs on its own.
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val scope = rememberCoroutineScope()
    var asking by remember { mutableStateOf(false) }
    var answer by remember { mutableStateOf<com.erelay.relay.Updates.Answer?>(null) }
    Pane(icon = Glyph.refresh, title = "Updates",
        help = "One request to GitHub for the public list of releases, only when you press the " +
            "button. Nothing about this phone is sent with it.") {
        val a = answer
        Text(when {
            asking -> "Asking GitHub…"
            a == null -> "Copies passed along from person to person never hear of a newer one. Check here."
            !a.ok -> a.error
            a.newer -> "Relay ${a.latest} is out. This is ${core.appVersion}."
            else -> "This is the newest: ${core.appVersion}."
        }, style = Type.small.copy(color = if (a != null && !a.ok) Tone.fail else Tone.textMuted))
        ButtonRow {
            if (a != null && a.ok && a.newer) {
                Btn("Get ${a.latest}", {
                    try {
                        ctx.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW,
                            android.net.Uri.parse(a.url)))
                    } catch (e: Exception) {
                        core.copy(a.url)
                    }
                }, strong = true, icon = Glyph.arrowDown)
            }
            Btn(if (asking) "Checking…" else "Check for updates", {
                asking = true
                scope.launch {
                    answer = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) {
                        com.erelay.relay.Updates.check(core.appVersion)
                    }
                    answer?.let(core::heardOf)
                    asking = false
                }
            }, enabled = !asking)
        }
    }
}

@Composable
private fun Line(label: String, value: String) {
    Row(Modifier.fillMaxWidth().padding(vertical = 4.dp)) {
        Text(label, style = Type.small, modifier = Modifier.widthIn(min = 56.dp).padding(end = 8.dp))
        Text(value, style = Type.mono.copy(color = Tone.textMuted, fontWeight = FontWeight.Normal))
    }
}

/** A number with a minus and a plus: how many, when the answer is a count. */
@Composable
private fun Stepper(value: Int, enabled: Boolean = true, onChange: (Int) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        IconButton(Glyph.minus, "One fewer", { onChange((value - 1).coerceAtLeast(1)) },
            size = 40.dp, enabled = enabled && value > 1)
        Text(value.toString(), style = Type.strong.copy(fontFamily = com.erelay.relay.ui.theme.Mono,
            color = if (enabled) Tone.text else Tone.textOff),
            modifier = Modifier.widthIn(min = 34.dp), textAlign = TextAlign.Center)
        IconButton(Glyph.plus, "One more", { onChange((value + 1).coerceAtMost(500)) },
            size = 40.dp, enabled = enabled && value < 500)
    }
}
