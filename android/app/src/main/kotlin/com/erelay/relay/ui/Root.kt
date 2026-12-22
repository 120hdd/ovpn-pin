package com.erelay.relay.ui

import android.app.Activity
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.erelay.relay.data.Mode
import com.erelay.relay.data.RelayCore
import com.erelay.relay.data.Way
import com.erelay.relay.data.OWN_SERVER
import kotlinx.coroutines.launch

/** What the window is, before it can be the main screen. */
enum class Gate { LOADING, INTRO, WELCOME, SETUP, READY }

/** Which sheet is over the main screen, if any. */
enum class Over { NONE, PICKER, PREFS, LOG, DROP }

/** A sheet that can open over another one. */
enum class Over2 { NONE, SOURCES, ADD_ACCOUNT }

/**
 * The window: the main screen, and whichever sheet is over it.
 *
 * Holds the one thing only an Activity can do - show Android's VPN consent -
 * and hands every other action straight to the core.
 */
@Composable
fun Root(core: RelayCore, homeAsks: Int = 0) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    val conn by core.conn.collectAsStateWithLifecycle()
    val realIp by core.realIp.collectAsStateWithLifecycle()
    val realIpAsked by core.realIpAsked.collectAsStateWithLifecycle()
    val seen by core.seen.collectAsStateWithLifecycle()
    val seenFailed by core.seenFailed.collectAsStateWithLifecycle()
    val traffic by core.traffic.collectAsStateWithLifecycle()
    val way by core.way.collectAsStateWithLifecycle()
    val tunnel by core.tunnel.collectAsStateWithLifecycle()
    val picked by core.picked.collectAsStateWithLifecycle()
    val countries by core.countries.collectAsStateWithLifecycle()
    val serverCount by core.serverCount.collectAsStateWithLifecycle()
    val loaded by core.loaded.collectAsStateWithLifecycle()
    val accounts by core.accounts.collectAsStateWithLifecycle()
    val dead by core.dead.collectAsStateWithLifecycle()
    val update by core.update.collectAsStateWithLifecycle()
    val favourites by core.favourites.collectAsStateWithLifecycle()
    val sort by core.sort.collectAsStateWithLifecycle()
    val reach by core.reach.collectAsStateWithLifecycle()
    val sources by core.sources.collectAsStateWithLifecycle()
    val source by core.source.collectAsStateWithLifecycle()
    val cards by core.cards.collectAsStateWithLifecycle()
    val allowLan by core.allowLan.collectAsStateWithLifecycle()
    val pinPlan by core.pinPlan.collectAsStateWithLifecycle()
    val pinRun by core.pinRun.collectAsStateWithLifecycle()
    val feel by core.feel.collectAsStateWithLifecycle()
    androidx.compose.runtime.SideEffect {
        com.erelay.relay.ui.theme.Tone.palette = com.erelay.relay.ui.theme.Palette.of(feel.theme)
        com.erelay.relay.ui.theme.Tone.signal = feel.orbColors != "desktop"
    }

    var over by rememberSaveable { mutableStateOf(Over.NONE) }
    var over2 by rememberSaveable { mutableStateOf(Over2.NONE) }
    var notice by remember { mutableStateOf("") }
    // Which page Settings opens on: the menu from the gear, a page from the welcome.
    var prefsStart by rememberSaveable { mutableStateOf("menu") }
    // The notification was tapped: home, with nothing open over it.
    LaunchedEffect(homeAsks) {
        if (homeAsks > 0) {
            over = Over.NONE
            over2 = Over2.NONE
        }
    }
    // Which provider the add-account sheet opens on: the card it came from.
    var addFor by rememberSaveable { mutableStateOf("surfshark") }
    var said by remember { mutableStateOf<Pair<String, Boolean>?>(null) }
    var pendingCode by rememberSaveable { mutableStateOf("auto") }
    // How long the last tunnel carried, for the line after it closes.
    var lastSince by remember { mutableStateOf(0L) }
    var closedMinutes by remember { mutableStateOf<Int?>(null) }

    // The meter runs only while the window is in front of somebody.
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    var foreground by remember { mutableStateOf(true) }
    DisposableEffect(lifecycle) {
        val watch = LifecycleEventObserver { _, e ->
            when (e) {
                Lifecycle.Event.ON_START -> { foreground = true; core.meter(true) }
                Lifecycle.Event.ON_STOP -> { foreground = false; core.meter(false) }
                else -> Unit
            }
        }
        lifecycle.addObserver(watch)
        onDispose { lifecycle.removeObserver(watch); core.meter(false) }
    }

    // The connection coming up is the moment this app exists for; it is
    // felt as well as seen. A failure gets the heavier pattern.
    val haptics = androidx.compose.ui.platform.LocalHapticFeedback.current
    var lastMode by remember { mutableStateOf(conn.mode) }
    LaunchedEffect(conn.mode) {
        if (conn.mode != lastMode && feel.haptics) {
            when (conn.mode) {
                Mode.ON -> haptics.performHapticFeedback(androidx.compose.ui.hapticfeedback.HapticFeedbackType.Confirm)
                Mode.FAIL -> haptics.performHapticFeedback(androidx.compose.ui.hapticfeedback.HapticFeedbackType.Reject)
                else -> Unit
            }
        }
        lastMode = conn.mode
    }

    LaunchedEffect(conn.mode, conn.since) {
        if (conn.mode == Mode.ON) {
            lastSince = conn.since
            closedMinutes = null
        } else if (conn.mode == Mode.OFF && lastSince > 0) {
            closedMinutes = minutes(lastSince)
            lastSince = 0
        }
        if (conn.mode != Mode.OFF) said = null
    }

    val consent = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) { r ->
        if (r.resultCode == Activity.RESULT_OK) {
            val out = core.connect(pendingCode)
            if (!out.ok) said = out.text to true
        } else {
            core.consentRefused()
        }
    }

    fun consentThenConnect(code: String) {
        val ask = core.consent()
        if (ask != null) {
            consent.launch(ask)
        } else {
            val out = core.connect(code)
            if (!out.ok) said = out.text to true
        }
    }

    val notifications = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        // Whatever the answer, the connect it interrupted goes ahead.
        consentThenConnect(pendingCode)
    }

    fun connect(code: String) {
        pendingCode = code
        said = null
        core.ready().let { if (!it.ok) { said = it.text to true; return } }
        if (core.shouldAskNotifications()) {
            core.askedNotifications()
            notifications.launch(android.Manifest.permission.POST_NOTIFICATIONS)
            return
        }
        consentThenConnect(code)
    }

    // A folder of configs, from Android's own picker. Copied in by the core.
    val importer = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        if (uri != null) scope.launch {
            val r = core.importTree(uri)
            notice = r.text
            Toast.makeText(context, r.text, Toast.LENGTH_LONG).show()
        }
    }

    fun copy(text: String) {
        core.copy(text)
        Toast.makeText(context, "Copied $text", Toast.LENGTH_SHORT).show()
    }

    val names = remember(countries) { countries.associate { it.code to it.name } }
    val credentialOnFile by core.hasCredentials.collectAsStateWithLifecycle()
    val hasCredentials = accounts.any { it.signedIn } || credentialOnFile
    // Nothing to connect with or through: no account, no servers, no server of
    // its own. That is a first run, and it gets a question rather than a
    // Connect button that cannot work.
    val introSeen by core.introSeen.collectAsStateWithLifecycle()
    val setup by core.setup.collectAsStateWithLifecycle()
    // Usable means something to connect with: an account with servers to race,
    // or a server of its own. Until then the window is the way to get there,
    // not a Connect button that cannot work.
    val usable = (hasCredentials && serverCount > 0) || (OWN_SERVER && tunnel.ready)
    // A way through your own server saved by a build that offered one, or a
    // relay switched on whose key has since gone.
    LaunchedEffect(way, tunnel.ready) {
        if ((!OWN_SERVER && way == Way.SERVER) || (way == Way.SERVER_EXIT && !tunnel.ready)) {
            core.setWay(Way.PROVIDER)
        }
    }
    val notes by core.notes.collectAsStateWithLifecycle()
    val notesSeen by core.notesSeen.collectAsStateWithLifecycle()
    var relaySheet by rememberSaveable { mutableStateOf(false) }
    // NordVPN's sign-in window: opened from Add account, over everything else.
    var nordSheet by rememberSaveable { mutableStateOf(false) }
    // Firefox VPN's, the same way.
    var firefoxSheet by rememberSaveable { mutableStateOf(false) }
    val gate = when {
        !loaded -> Gate.LOADING
        usable -> Gate.READY
        !introSeen -> Gate.INTRO
        hasCredentials -> Gate.SETUP
        else -> Gate.WELCOME
    }
    // Signed in with nothing to race: fetch and pin, without being asked.
    LaunchedEffect(gate) {
        if (gate == Gate.SETUP && !setup.running && setup.step != "failed") core.prepareServers()
    }
    val showWelcome = gate != Gate.READY

    // What changed, once, after an update. A first run (no intro seen when
    // this window first opened) only records the version.
    val freshInstall = remember { !introSeen }
    var news by remember { mutableStateOf<List<com.erelay.relay.data.WhatsNew.Entry>>(emptyList()) }
    var newsAsked by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(gate) {
        if (gate == Gate.READY && !newsAsked) {
            newsAsked = true
            news = core.whatsNew(freshInstall)
        }
    }

    val (hint, hintBad) = said ?: hintOf(conn, way, seen, seenFailed, loaded, serverCount,
        countries.size, hasCredentials, picked, names, closedMinutes)
    // Every line the home screen says goes to the bell, as on the desktop.
    LaunchedEffect(hint, hintBad) { core.note(hint, hintBad) }

    androidx.compose.runtime.CompositionLocalProvider(LocalFeel provides feel) {
    Box(Modifier.fillMaxSize()) {
        when (gate) {
            Gate.LOADING -> Backdrop {}
            Gate.INTRO -> Intro(paused = !foreground || over2 != Over2.NONE) { core.markIntroSeen() }
            Gate.WELCOME -> Welcome(
                paused = !foreground || over != Over.NONE || over2 != Over2.NONE,
                onProvider = { provider -> addFor = provider; over2 = Over2.ADD_ACCOUNT },
                onServer = if (!OWN_SERVER) null else ({
                    core.setWay(Way.SERVER)
                    prefsStart = "connection"
                    over = Over.PREFS
                }),
            )
            Gate.SETUP -> SetupScreen(
                setup = setup, run = pinRun,
                paused = !foreground || over2 != Over2.NONE,
                onRetry = { scope.launch { core.prepareServers() } },
                onOtherAccount = { over2 = Over2.ADD_ACCOUNT },
                // The list is already fetched: pin it again, directly, this once.
                onDirect = { scope.launch {
                    core.prepareServers(only = setup.provider.ifEmpty { null }, route = "direct", fetch = false)
                } },
                onPinSettings = { prefsStart = "servers"; over = Over.PREFS },
            )
            Gate.READY -> Unit
        }
        WhatsNewDialog(news) { news = emptyList() }
        if (gate == Gate.READY) Home(
            HomeState(
                conn = conn, realIp = realIp, realIpAsked = realIpAsked, seen = seen,
                seenFailed = seenFailed, traffic = traffic, way = way,
                tunnelReady = tunnel.ready, picked = picked,
                pickLabel = nameOfPick(picked, names, countries.associate { it.code to it.cities }),
                countries = countries.size,
                known = countries.mapTo(HashSet()) { it.code.substringBefore('/').lowercase() },
                serverCount = serverCount, loaded = loaded, hasCredentials = hasCredentials,
                deadCount = dead.dead, hint = hint, hintBad = hintBad, feel = feel,
                relayHost = tunnel.domain, notes = notes, notesSeen = notesSeen,
            ),
            orbPaused = over != Over.NONE || over2 != Over2.NONE || !foreground || showWelcome,
            onLog = { over = Over.LOG },
            onSettings = { prefsStart = "menu"; over = Over.PREFS },
            // No key yet: ask for one. Otherwise switch, and move a tunnel
            // that is up onto the new way at once.
            onRelay = {
                if (!tunnel.ready) relaySheet = true
                else {
                    core.setWay(if (way == Way.SERVER_EXIT) Way.PROVIDER else Way.SERVER_EXIT)
                    if (conn.mode == Mode.ON) connect(picked)
                }
            },
            onNotesRead = { core.notesRead() },
            onNotesClear = { core.clearNotes() },
            update = update,
            onUpdate = { core.installUpdate() },
            onWay = { core.setWay(it) },
            onPick = { over = Over.PICKER },
            onAct = {
                when (conn.mode) {
                    Mode.BUSY, Mode.ON -> core.disconnect()
                    else -> connect(if (way == Way.SERVER) "auto" else picked)
                }
            },
            onCopy = ::copy,
            // A fresh race through a fresh exit: the service drops the old
            // tunnel itself when asked to start another.
            onReconnect = { if (conn.mode == Mode.ON) connect(if (way == Way.SERVER) "auto" else picked) },
        )

        Picker(
            open = over == Over.PICKER,
            m = PickerModel(
                countries = countries, favourites = favourites, sort = sort, picked = picked,
                reach = reach, sources = sources, source = source,
                exitsIn = { core.exitsIn(it) },
                onSort = { core.setSort(it) },
                onStar = { code -> scope.launch { core.toggleFavourite(code) } },
                onTest = { code -> core.testReach(code).let { if (!it.ok) Toast.makeText(context, it.text, Toast.LENGTH_SHORT).show() } },
                onCancelTest = { core.cancelReach() },
                onChoose = { code ->
                    core.remember(code)
                    over = Over.NONE
                    // Choosing is the answer to the question the button asked:
                    // it connects, moving the tunnel if one is up.
                    if (conn.mode != Mode.BUSY) connect(code)
                },
                onSources = { over2 = Over2.SOURCES },
                onTestAll = { core.quickTest().let { if (!it.ok) Toast.makeText(context, it.text, Toast.LENGTH_SHORT).show() } },
                onShowAll = { scope.launch { core.setSource("all") } },
                relayOn = way == Way.SERVER_EXIT && tunnel.ready,
            ),
            onClose = { over = Over.NONE },
        )

        Prefs(
            open = over == Over.PREFS, core = core, accounts = accounts, cards = cards,
            tunnel = tunnel, allowLan = allowLan, serverCount = serverCount,
            countryCount = countries.size, pinPlan = pinPlan, pinRun = pinRun,
            deadCount = dead.dead, asideCount = dead.aside,
            onClose = { over = Over.NONE; notice = "" },
            onAddAccount = { provider -> addFor = provider; over2 = Over2.ADD_ACCOUNT },
            onImport = { importer.launch(null) },
            onDrop = { over = Over.DROP },
            notice = notice,
            start = prefsStart,
            feel = feel,
            onFeel = { core.setFeel(it) },
        )

        RelayKeySheet(relaySheet, core,
            onClose = { relaySheet = false },
            onSaved = { host ->
                relaySheet = false
                Toast.makeText(context, "Relay on, through $host", Toast.LENGTH_SHORT).show()
            },
            onSetup = { relaySheet = false; prefsStart = "relay"; over = Over.PREFS })

        LogSheet(over == Over.LOG, live = conn.mode == Mode.ON, hosts = { core.hosts() },
            onClose = { over = Over.NONE })

        DropSheet(over == Over.DROP, dead,
            drop = { core.dropExits(it) }, restore = { core.restoreDropped(it) },
            onClose = { over = Over.NONE })

        SourceSheet(over2 == Over2.SOURCES, sources, source,
            onPick = { key -> scope.launch {
                val r = core.setSource(key)
                if (!r.ok) Toast.makeText(context, r.text, Toast.LENGTH_SHORT).show()
                over2 = Over2.NONE
            } },
            onImport = { over2 = Over2.NONE; importer.launch(null) },
            onClose = { over2 = Over2.NONE })

        AddAccount(over2 == Over2.ADD_ACCOUNT, provider = addFor,
            onClose = { over2 = Over2.NONE },
            addSurfshark = { label, user, pass -> core.addSurfshark(label, user, pass) },
            beginWindscribe = { label, user, pass -> core.beginWindscribe(label, user, pass) },
            restartWindscribe = { core.restartWindscribe() },
            cancelWindscribe = { core.cancelWindscribe() },
            finishWindscribe = { token, solution, xs, ys, code -> core.finishWindscribe(token, solution, xs, ys, code) },
            onNordLogin = { over2 = Over2.NONE; nordSheet = true },
            onFirefoxLogin = { over2 = Over2.NONE; firefoxSheet = true },
            counts = accounts.groupingBy { it.provider }.eachCount(),
            onDone = { msg, added ->
                // A new account's provider is fetched and pinned at once, if
                // it has no servers yet (RelayCore.accountAdded). On a first
                // run the setup screen shows it; added later from Settings,
                // the progress shows under the provider cards in Accounts.
                notice = msg
                over2 = Over2.NONE
                core.accountAdded(added)
            })

        FirefoxLoginWindow(
            open = firefoxSheet,
            lend = { core.lendPageProxy() },
            giveBack = { core.returnPageProxy() },
            session = { core.firefoxSession(it) },
            finish = { session, email -> core.finishFirefox(session, email) },
            onClose = { firefoxSheet = false },
            onDone = { msg ->
                firefoxSheet = false
                notice = msg
                prefsStart = "accounts"
                over = Over.PREFS
            })

        NordLoginWindow(
            open = nordSheet,
            begin = { core.beginNord() },
            lend = { core.lendPageProxy() },
            giveBack = { core.returnPageProxy() },
            exchangeFrom = { core.nordExchange(it) },
            finish = { login, token -> core.finishNord(login, token) },
            onClose = { nordSheet = false },
            onDone = { msg ->
                // The credential is kept and its servers fetched inside
                // finishNord; this only says so and lands on Accounts.
                nordSheet = false
                notice = msg
                prefsStart = "accounts"
                over = Over.PREFS
            })
    }
    }



    LaunchedEffect(Unit) { scope.launch { core.refreshList() } }
    // An account swapped for the next one, said as it happens.
    LaunchedEffect(Unit) {
        core.events.collect { Toast.makeText(context, it, Toast.LENGTH_LONG).show() }
    }
}

/**
 * The line under the card. The desktop's sentences, with the ones about
 * Windows said the way a phone means them.
 */
private fun hintOf(
    conn: com.erelay.relay.data.Conn, way: Way, seen: com.erelay.relay.data.Place?,
    seenFailed: Boolean, loaded: Boolean, serverCount: Int, countries: Int,
    hasCredentials: Boolean, picked: String, names: Map<String, String>, closedMinutes: Int?,
): Pair<String, Boolean> = when (conn.mode) {
    Mode.ON -> {
        val claimed = if (way == Way.PROVIDER) conn.exitName.take(2).lowercase() else ""
        val measured = seen?.country.orEmpty()
        when {
            measured.isNotEmpty() && claimed.isNotEmpty() && measured != claimed &&
                !(measured == "gb" && claimed == "uk") ->
                "Sold as ${countryName(claimed)}, but its traffic really comes out in " +
                    "${countryName(measured)}. What websites see is the second one." to false
            seenFailed -> "Connected, but the independent check did not answer. " +
                "If pages load, it is fine." to false
            else -> "DNS is re-asked over HTTPS. UDP does not cross this tunnel." to false
        }
    }
    Mode.FAIL -> failureSaid(conn.failure.orEmpty(), picked, names) to (conn.failure != "cancelled")
    Mode.BUSY -> "" to false
    Mode.OFF -> when {
        closedMinutes != null && closedMinutes > 0 ->
            "Tunnel closed. Carried for $closedMinutes minute${if (closedMinutes == 1) "" else "s"}." to false
        closedMinutes != null -> "Tunnel closed." to false
        !loaded -> "" to false
        way == Way.PROVIDER && serverCount == 0 ->
            "No servers yet. Get them under Settings → Accounts." to false
        way == Way.PROVIDER && !hasCredentials ->
            "Add an account under Settings → Accounts to connect." to false
        way == Way.PROVIDER -> "$countries countries ready." to false
        else -> "" to false
    }
}

/** The core's word for why, turned into what to do about it. */
fun failureSaid(why: String, picked: String, names: Map<String, String>): String = when {
    why.startsWith("all-refused") -> if (picked == "auto")
        "No server accepted just now. That happens — wait a moment and try again."
    else "No ${nameOfPick(picked, names)} server accepted just now. Try again, or let it take " +
        "whichever answers first."
    why.startsWith("credentials-refused") ->
        "${why.removePrefix("credentials-refused").trimStart(':', ' ').ifEmpty { "Every server turned this account away" }}. " +
            "So this is the account rather than the servers. " +
            if ("Windscribe" in why && "Surfshark" !in why)
                "Sign in to it again under Settings → Accounts, or add another account."
            else "Check the service username and password on the provider's manual-setup page " +
                "— they are not the email you log in with, and they change when you reset them " +
                "there. Another account added under Settings → Accounts is tried next."
    // Turned away here while the provider's other exits took the account:
    // the account is fine, this place is not having it.
    why.startsWith("place-refused") ->
        "The ${nameOfPick(picked, names)} servers turned this account away, but the " +
            "provider's other servers took it, so the account is fine. Pick another place, " +
            "or try this one again later."
    // Windscribe's API said why every server refused: a used-up free month,
    // a lapsed Pro plan, a ban. The sentence is the core's, numbers and all.
    why.startsWith("windscribe-limit") ->
        why.removePrefix("windscribe-limit").trimStart(':', ' ')
            .ifEmpty { "This Windscribe account has used up what it is allowed." }
    why.startsWith("no-servers") -> "No servers for that country."
    why.startsWith("no-credentials") || why.startsWith("no credentials") ->
        "There is no account to sign in with. Add one under Settings → Accounts."
    why.startsWith("permission refused") ->
        "Android was not given permission to start a VPN. Connect again and allow it."
    why.startsWith("cancelled") -> "Cancelled."
    why.isNotEmpty() -> "Could not connect: $why"
    else -> "Could not connect. Try once more."
}
