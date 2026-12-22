package com.erelay.relay.data

import android.app.Application
import android.content.BroadcastReceiver
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import com.erelay.relay.UpdateInstall
import com.erelay.relay.Updates
import android.content.IntentFilter
import android.content.pm.ApplicationInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.net.VpnService
import android.os.PersistableBundle
import android.util.Base64
import android.util.Log
import androidx.core.content.ContextCompat
import com.erelay.relay.Accounts
import com.erelay.relay.PhoneExport
import com.erelay.relay.AppFiles
import com.erelay.relay.Import
import com.erelay.relay.Pin
import com.erelay.relay.Providers
import com.erelay.relay.RelayVpnService
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.concurrent.atomic.AtomicBoolean
import org.json.JSONArray
import org.json.JSONObject
import relay.Client
import relay.PinProgress
import relay.ReachProgress
import relay.Relay

/**
 * A yes or a sentence: what every action hands back to the screen. [code] is
 * the provider's own number when it has one - Windscribe's 1340 and 1341 ask
 * for a two-factor code, which the sign-in answers differently from a no.
 */
data class Said(val ok: Boolean, val text: String = "", val code: Int = 0) {
    companion object {
        /** [code] of a pin refused because it is set to go through a tunnel that is not up. */
        const val NO_TUNNEL = 4501

        val OK = Said(true)
        fun no(why: String) = Said(false, why)
    }
}

/** Where a phone with nothing chosen connects: the desktop's default too. */
const val DEFAULT_PICK = "de"

/** Windscribe's "two-factor code needed" and "that code was wrong". */
/** A name the core matches to no file: "offer nothing", where "" would mean everything. */
private const val NOTHING = "\u0000none"

/** Whose exit a config is, from its name - Windscribe's carry ".ws.", NordVPN's ".nv.", Firefox's ".fx.". */
fun providerOfFile(name: String): String = when {
    name.contains(".ws.") -> com.erelay.relay.Accounts.WINDSCRIBE
    name.contains(".nv.") -> com.erelay.relay.Accounts.NORDVPN
    name.contains(".fx.") -> com.erelay.relay.Accounts.FIREFOX
    else -> com.erelay.relay.Accounts.SURFSHARK
}

/** The four providers, in the order every list shows them. */
val PROVIDERS = listOf(
    com.erelay.relay.Accounts.SURFSHARK,
    com.erelay.relay.Accounts.WINDSCRIBE,
    com.erelay.relay.Accounts.NORDVPN,
    com.erelay.relay.Accounts.FIREFOX,
)

const val WS_NEED_2FA = 1340
const val WS_BAD_2FA = 1341

/**
 * Everything the window knows and can do, in one place.
 *
 * What MainActivity and Bridge.kt were in the Flutter build, minus the page:
 * the same calls into the core and the same preferences under the same names,
 * so an install over the Flutter build keeps its picks, stars and server.
 * Results are typed state instead of JSON for a page to parse.
 *
 * Every call into Go blocks, so every one of them runs on [io]. The screens
 * read the flows and call the suspend functions from their own scope.
 *
 * [RelayVpnService] still owns the tunnel. Nothing here is bound to it: it
 * publishes into its companion and broadcasts, and this reads.
 */

class RelayCore(private val app: Application) {

    private val prefs = app.getSharedPreferences("relay", Context.MODE_PRIVATE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val io = Dispatchers.IO

    // -- state ----------------------------------------------------------------

    private val _conn = MutableStateFlow(Conn())
    val conn: StateFlow<Conn> = _conn.asStateFlow()

    private val _realIp = MutableStateFlow<Place?>(null)
    val realIp: StateFlow<Place?> = _realIp.asStateFlow()
    private val _realIpAsked = MutableStateFlow(false)
    val realIpAsked: StateFlow<Boolean> = _realIpAsked.asStateFlow()

    /** What the internet says the tunnel comes out as. Null until checked. */
    private val _seen = MutableStateFlow<Place?>(null)
    val seen: StateFlow<Place?> = _seen.asStateFlow()
    private val _seenFailed = MutableStateFlow(false)
    val seenFailed: StateFlow<Boolean> = _seenFailed.asStateFlow()

    private val _traffic = MutableStateFlow(Traffic())
    val traffic: StateFlow<Traffic> = _traffic.asStateFlow()

    private val _countries = MutableStateFlow<List<Country>>(emptyList())
    val countries: StateFlow<List<Country>> = _countries.asStateFlow()
    private val _serverCount = MutableStateFlow(0)
    val serverCount: StateFlow<Int> = _serverCount.asStateFlow()
    private val _loaded = MutableStateFlow(false)
    val loaded: StateFlow<Boolean> = _loaded.asStateFlow()

    private val _sources = MutableStateFlow<List<Source>>(emptyList())
    val sources: StateFlow<List<Source>> = _sources.asStateFlow()
    private val _source = MutableStateFlow(prefs.getString("source", "all") ?: "all")
    val source: StateFlow<String> = _source.asStateFlow()

    // Germany with nothing chosen. "auto" (fastest available) is no longer
    // offered in the list, so a phone still set to it moves to the default,
    // as the desktop does, rather than keeping a choice it cannot show.
    private val _picked = MutableStateFlow(
        (prefs.getString("picked", DEFAULT_PICK) ?: DEFAULT_PICK).let { if (it == "auto" || it.isBlank()) DEFAULT_PICK else it })
    val picked: StateFlow<String> = _picked.asStateFlow()
    private val _favourites = MutableStateFlow(favouriteSet().toSet())
    val favourites: StateFlow<Set<String>> = _favourites.asStateFlow()
    private val _sort = MutableStateFlow(Sort.of(prefs.getString("sortBy", "ping")))
    val sort: StateFlow<Sort> = _sort.asStateFlow()

    private val _way = MutableStateFlow(Way.of(prefs.getString("mode", "surfshark")))
    val way: StateFlow<Way> = _way.asStateFlow()
    private val _allowLan = MutableStateFlow(prefs.getBoolean("allowLan", true))
    val allowLan: StateFlow<Boolean> = _allowLan.asStateFlow()
    /** Settings → Connection: browsers' UDP never around the exit (RelayVpnService.splitInto). */
    private val _webrtcGuard = MutableStateFlow(prefs.getBoolean("webrtcGuard", false))
    val webrtcGuard: StateFlow<Boolean> = _webrtcGuard.asStateFlow()
    /** Settings → Connection: the phone's position follows the exit (GeoMock). */
    private val _geoSpoof = MutableStateFlow(prefs.getBoolean("geoSpoof", false))
    val geoSpoof: StateFlow<Boolean> = _geoSpoof.asStateFlow()
    private val _lanShare = MutableStateFlow(prefs.getBoolean("lanShare", false))
    /** Settings → Share this connection: whether to offer the tunnel to the Wi-Fi it is on. */
    val lanShare: StateFlow<Boolean> = _lanShare.asStateFlow()
    private val _lanSharePort = MutableStateFlow(prefs.getInt("lanSharePort", 8877))
    val lanSharePort: StateFlow<Int> = _lanSharePort.asStateFlow()
    private val _lanSharePassword = MutableStateFlow(prefs.getString("lanSharePassword", "").orEmpty())
    val lanSharePassword: StateFlow<String> = _lanSharePassword.asStateFlow()
    private val _lanState = MutableStateFlow(LanShareState())
    /** What the core says the share is doing right now; refreshed while the screen is visible. */
    val lanState: StateFlow<LanShareState> = _lanState.asStateFlow()
    private val _tunnel = MutableStateFlow(readTunnel())
    val tunnel: StateFlow<TunnelPlan> = _tunnel.asStateFlow()

    // Up here with the rest of the state rather than beside the functions
    // that use them, because readService() runs from init and resets one of
    // them: a property declared below init is still null when init runs.
    private val _split = MutableStateFlow(readSplit())
    /** Settings → Split tunnel. The service reads the same prefs when it builds the interface. */
    val split: StateFlow<SplitPlan> = _split.asStateFlow()
    private val _iranApps = MutableStateFlow<Set<String>>(emptySet())
    /** The core's list of Iranian apps, by package. Empty until read, once, off the main thread. */
    val iranApps: StateFlow<Set<String>> = _iranApps.asStateFlow()
    private val _splitPending = MutableStateFlow(false)
    /**
     * The split tunnel was changed while a tunnel was up, which was built with
     * the old one. Cleared when that tunnel goes down or another is started.
     */
    val splitPending: StateFlow<Boolean> = _splitPending.asStateFlow()

    // Up here for the same reason as the split's: declared below init, a
    // property is still unset when something launched from init gets to it.
    private val _export = MutableStateFlow(readExport(ExportRun()))
    /** Settings → Share with other devices: whether it can run, how it is going, what it made last. */
    val export: StateFlow<ExportRun> = _export.asStateFlow()
    private val _exportPicks = MutableStateFlow(prefLines("exportPicks"))
    /** The locations chosen to share, as pick codes, in the order their slots are given out. */
    val exportPicks: StateFlow<List<String>> = _exportPicks.asStateFlow()
    /** Every location on the phone, for the share chooser; null until asked, and after the folder changes. */
    @Volatile private var shareList: List<Country>? = null

    private val _accounts = MutableStateFlow<List<Account>>(emptyList())
    val accounts: StateFlow<List<Account>> = _accounts.asStateFlow()
    private val _cards = MutableStateFlow(PROVIDERS.associateWith { ProviderCard() })
    val cards: StateFlow<Map<String, ProviderCard>> = _cards.asStateFlow()

    // -- which providers, and what to do when an account is turned away ---------

    /**
     * Whether exits are drawn from a provider at all - the desktop's tick on
     * each provider, a switch here. Separate from whether it has an account:
     * an account can be signed in and still be one you want no exits from
     * today. Off means its exits leave the list and the race, and its
     * credential is not handed to the service.
     */
    fun providerOn(provider: String): Boolean =
        provider !in (prefs.getStringSet("providersOff", emptySet()) ?: emptySet())

    private fun readProvidersOn(): Map<String, Boolean> =
        PROVIDERS.associateWith { providerOn(it) }

    private val _providersOn = MutableStateFlow(readProvidersOn())
    val providersOn: StateFlow<Map<String, Boolean>> = _providersOn.asStateFlow()

    suspend fun setProviderOn(provider: String, on: Boolean): Said = withContext(io) {
        val off = (prefs.getStringSet("providersOff", emptySet()) ?: emptySet()).toMutableSet()
        // Counted among the providers there is an account for: the others
        // are not shown, so "on" says nothing about them.
        if (!on && PROVIDERS.filter { credentials(it) != null }.all { it == provider || it in off }) {
            return@withContext Said.no("Keep one provider on: with the others off there is " +
                "nothing to connect through.")
        }
        if (on) off.remove(provider) else off.add(provider)
        prefs.edit().putStringSet("providersOff", off).apply()
        _providersOn.value = readProvidersOn()
        refreshList()
        refreshAccounts()
        Said(true, "${Accounts.title(provider)} is ${if (on) "on" else "off"}." +
            if (on) "" else " Its exits are left out until it is on again.")
    }

    /** A provider's credential, when it is on - what connecting may use. */
    private fun usable(provider: String) = if (providerOn(provider)) credentials(provider) else null

    /**
     * Try the next account when the one in use is turned away: per provider,
     * on unless turned off - the desktop's default.
     */
    private fun readFailover(): Map<String, Boolean> =
        PROVIDERS.associateWith { prefs.getBoolean("failover:$it", true) }

    private val _failover = MutableStateFlow(readFailover())
    val failover: StateFlow<Map<String, Boolean>> = _failover.asStateFlow()

    fun setFailover(provider: String, on: Boolean) {
        prefs.edit().putBoolean("failover:$provider", on).apply()
        _failover.value = readFailover()
    }

    /** Something worth a toast: an account swapped for the next one. */
    private val _events = kotlinx.coroutines.flow.MutableSharedFlow<String>(extraBufferCapacity = 4)
    val events: kotlinx.coroutines.flow.SharedFlow<String> = _events

    /** How many of each NordVPN city's servers to keep: any number, 0 for every one. */
    private val _nordPerCity = MutableStateFlow(prefs.getInt("nordPerCity", 10).coerceIn(0, 500))
    val nordPerCity: StateFlow<Int> = _nordPerCity.asStateFlow()

    fun setNordPerCity(n: Int) {
        val clean = if (n < 0) 10 else n.coerceAtMost(500)
        prefs.edit().putInt("nordPerCity", clean).apply()
        _nordPerCity.value = clean
    }

    private val _quickAt = MutableStateFlow(prefs.getLong("quickAt", 0L)) // quickKey() once the vantage is set
    /** When one exit per country was last timed, in epoch milliseconds; 0 for never. */
    val quickAt: StateFlow<Long> = _quickAt.asStateFlow()

    private val _reach = MutableStateFlow(ReachRun())
    val reach: StateFlow<ReachRun> = _reach.asStateFlow()

    private val _dead = MutableStateFlow(DeadExits())
    val dead: StateFlow<DeadExits> = _dead.asStateFlow()

    private val _pinPlan = MutableStateFlow(PinPlan())
    val pinPlan: StateFlow<PinPlan> = _pinPlan.asStateFlow()
    private val _pinRun = MutableStateFlow(PinRun())
    val pinRun: StateFlow<PinRun> = _pinRun.asStateFlow()

    private val _introSeen = MutableStateFlow(prefs.getBoolean("introSeen", false))
    val introSeen: StateFlow<Boolean> = _introSeen.asStateFlow()

    fun markIntroSeen() {
        prefs.edit().putBoolean("introSeen", true).apply()
        _introSeen.value = true
    }

    private val _setup = MutableStateFlow(Setup())
    val setup: StateFlow<Setup> = _setup.asStateFlow()

    /**
     * Make a signed-in provider usable: fetch its published servers, then pin
     * them to real addresses, one after the other. An account on its own is
     * not something to connect with - the folder it races is empty until
     * both have run - so this runs on its own the moment an account is
     * added, rather than waiting for somebody to find two buttons in Settings.
     *
     * Every signed-in provider with no servers yet, or just [only].
     */
    /**
     * [route] is the pin's route for this run only; with [fetch] false the
     * server list already fetched is pinned again without fetching it anew -
     * what "Pin directly" after a tunnel that was not up needs.
     */
    suspend fun prepareServers(only: String? = null, route: String? = null,
                               fetch: Boolean = true): Said =
        // In [scope], not the caller's: the screen that asked can go away
        // while the run is still going, and the run has to outlive it.
        scope.async {
            // A first sign-in asks twice at once - the form that took the
            // account and the setup screen it opens - so seeing that nobody
            // is at it and taking the turn have to be one step.
            if (!preparing.compareAndSet(false, true)) Said.no("Already getting servers ready.")
            else try { getServersReady(only, route, fetch) } finally { preparing.set(false) }
        }.await()

    private val preparing = AtomicBoolean(false)

    /**
     * A new account: its provider's servers fetched and pinned - but only
     * when that provider has none yet. A second account for a provider whose
     * servers are already pinned signs in to the same servers, and fetching
     * and pinning them all again made every added account start the pin
     * over. Says whether a fetch was started.
     */
    fun accountAdded(provider: String): Boolean {
        if ((_cards.value[provider]?.servers ?: 0) > 0) return false
        scope.launch { prepareServers(provider) }
        return true
    }

    private suspend fun getServersReady(only: String?, route: String?, fetch: Boolean): Said {
        val todo = PROVIDERS.filter { p ->
            if (only != null) p == only
            else credentials(p) != null && (_cards.value[p]?.servers ?: 0) == 0
        }
        for (p in todo) {
            // NordVPN's list carries each server's own address, so its configs
            // are written already pinned - the fetch is the whole of it, and
            // there is no pin step to run after.
            if (p == Accounts.NORDVPN || p == Accounts.FIREFOX) {
                if (fetch) {
                    _setup.value = Setup(running = true, step = "servers", provider = p)
                    val got = if (p == Accounts.FIREFOX) firefoxServers() else nordServers()
                    if (!got.ok) {
                        _setup.value = Setup(step = "failed", provider = p, error = got.text, failedAt = "servers")
                        return got
                    }
                }
                refreshList()
                continue
            }
            if (fetch) {
                _setup.value = Setup(running = true, step = "servers", provider = p)
                val got = if (p == Accounts.SURFSHARK) surfsharkServers() else windscribeServers()
                if (!got.ok) {
                    _setup.value = Setup(step = "failed", provider = p, error = got.text, failedAt = "servers")
                    return got
                }
            }
            _setup.value = Setup(running = true, step = "pinning", provider = p)
            val aimed = pinFor(p)
            if (aimed.ok) {
                // Straight after Get servers, as the desktop's quick pin: no
                // connection test per address, which only labels a file it
                // writes anyway - Testing servers is what says which answer.
                // Measured on the 142 Surfshark locations, four addresses
                // each: 10.6 s without it, 41 s with it on a line where every
                // address answered, and 4 s more for each one that does not.
                val started = startPin(route, test = false, maxIPs = quickPerHost(p))
                if (!started.ok) {
                    _setup.value = Setup(step = "failed", provider = p, error = started.text,
                        failedAt = "pinning", noTunnel = started.code == Said.NO_TUNNEL)
                    return started
                }
                pinRun.first { !it.running }
            }
            refreshList()
        }
        if (_serverCount.value == 0) {
            val why = _pinRun.value.finished.ifEmpty { "No server answered. Try again in a moment." }
            _setup.value = Setup(step = "failed", error = why, failedAt = "pinning",
                provider = todo.lastOrNull().orEmpty())
            return Said.no(why)
        }
        _setup.value = Setup(step = "done")
        return Said.OK
    }

    private val _feel = MutableStateFlow(readFeel())
    val feel: StateFlow<Feel> = _feel.asStateFlow()

    private fun readFeel() = Feel(
        theme = prefs.getString("theme", "midnight") ?: "midnight",
        haptics = prefs.getBoolean("haptics", true),
        orbTap = prefs.getBoolean("orbTap", true),
        orbMotion = prefs.getBoolean("orbMotion", true),
        meter = prefs.getBoolean("meter", true),
        orbColors = prefs.getString("orbColors", "signal") ?: "signal",
    )

    fun setFeel(next: Feel) {
        prefs.edit()
            .putString("theme", next.theme)
            .putBoolean("haptics", next.haptics)
            .putBoolean("orbTap", next.orbTap)
            .putBoolean("orbMotion", next.orbMotion)
            .putBoolean("meter", next.meter)
            .putString("orbColors", next.orbColors)
            .apply()
        _feel.value = next
    }

    /**
     * Whether there is an account to connect with: Connect is off without one.
     * Kept, not read on demand - the window asked on every recomposition, which
     * was two files off the disk on the main thread for every redraw.
     */
    private val _hasCredentials = MutableStateFlow(false)
    val hasCredentials: StateFlow<Boolean> = _hasCredentials.asStateFlow()

    private fun readHasCredentials() {
        _hasCredentials.value = PROVIDERS.any { usable(it) != null }
    }

    // -- the service ------------------------------------------------------------

    private val statusReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) = readService()
    }

    init {
        ContextCompat.registerReceiver(
            app, statusReceiver, IntentFilter(RelayVpnService.ACTION_STATUS),
            ContextCompat.RECEIVER_NOT_EXPORTED)
        readService()
        scope.launch {
            Accounts.adopt(app)
            refreshList()
            refreshAccounts()
            refreshDead()
        }
        scope.launch { iranSet() }
        scope.launch { watchUpdates() }
        // Server + exit and the key, watched together: whenever either
        // changes, where the exits are judged from follows.
        scope.launch { combine(_way, _tunnel) { _, _ -> }.collect { syncVantage() } }
        whoami()
    }

    /** What the vantage was last set to: the server's host and how it is reached, or "". */
    private var vantageSet = ""

    /**
     * Where the exits are judged from: the user's server while connecting
     * goes through it (server + exit), this line otherwise. The desktop's
     * _sync_vantage. From the server, Testing servers and a country's bolt
     * dial every exit through the server's port that leaves there - the time,
     * the handshake and the sign-in are the server's - and the list reads
     * the server's own store, so it is ordered by what will actually connect.
     * An exit that answers this line says nothing about whether it answers
     * the server, and the other way round.
     */
    private suspend fun syncVantage() = withContext(io) {
        val cfg = if (_way.value == Way.SERVER_EXIT) relayConfig() else null
        val want = cfg?.let { "${it.domain}|${it.transport}|${it.pin}|${it.port}" }.orEmpty()
        if (want == vantageSet) return@withContext
        vantageSet = want
        try { Relay.setRelayVantage(cfg) } catch (e: Exception) {
            Log.w(RelayVpnService.TAG, "vantage: ${e.message}")
        }
        _quickAt.value = prefs.getLong(quickKey(), 0L)
        refreshList()
        refreshDead()
    }

    /** Whether the exits are judged from the user's server right now. */
    private fun relayed() = try { Relay.relayVantage().isNotEmpty() } catch (e: Exception) { false }

    /**
     * When Testing servers last ran from where the exits are judged now: a
     * run from this line says nothing about how stale the relay's times are.
     */
    private fun quickKey() = if (relayed()) "quickAtRelay" else "quickAt"

    /**
     * The service's companion, read into [conn].
     *
     * It publishes one sentence and a handful of numbers; the four looks
     * come from those. "failed: x" is the core's own word for why, and the
     * screens turn that word into advice.
     */
    private fun readService() {
        val note = RelayVpnService.status
        val up = RelayVpnService.exitAddress.isNotEmpty()
        var failed = note.startsWith("failed")
        // Turned away everywhere: the next account first, and busy meanwhile
        // rather than a failure that is about to stop being true.
        if (failed && !up) {
            val why = note.removePrefix("failed: ").removePrefix("failed")
            if (swapping) failed = false
            else if (answered != attempt && why.startsWith("credentials-refused")) {
                answered = attempt
                if (failOver(why)) failed = false
            }
        }
        val busy = !up && (swapping || (!failed && !note.startsWith("failed") && (RelayVpnService.total > 0 ||
            note.startsWith("racing") || note.startsWith("asked") ||
            note.startsWith("opening") || note.startsWith("finding") ||
            note.startsWith("checking"))))
        val mode = when {
            // Up, but its exit stopped carrying and another is being found.
            // Shown as working rather than as on: "connected" here is the
            // claim that was false for as long as nothing checked it.
            up && RelayVpnService.stalled -> Mode.BUSY
            up -> Mode.ON
            failed -> Mode.FAIL
            busy -> Mode.BUSY
            // A connect asked for but not yet seen by the service keeps the
            // window busy rather than flicking back to off.
            _conn.value.mode == Mode.BUSY && connecting -> Mode.BUSY
            else -> Mode.OFF
        }
        if (mode != Mode.BUSY) connecting = false
        // No tunnel, so none built with an old split: the next one reads the new.
        if (mode == Mode.OFF || mode == Mode.FAIL) _splitPending.value = false
        val was = _conn.value
        _conn.value = Conn(
            mode = mode,
            note = note,
            asked = RelayVpnService.asked,
            total = RelayVpnService.total,
            exitAddress = RelayVpnService.exitAddress,
            exitName = RelayVpnService.exitName,
            exitProvider = RelayVpnService.exitProvider,
            since = RelayVpnService.since,
            failure = if (failed) whyFailed(note.removePrefix("failed: ").removePrefix("failed")) else null,
        )
        if (up && was.exitAddress != RelayVpnService.exitAddress) startSeenAs()
        if (!up) {
            seenFor = ""
            _seen.value = null
            _seenFailed.value = false
        }
    }

    @Volatile private var connecting = false

    // -- the next account, when this one is turned away --------------------------

    /** What the last connect was toward, for the same pick again on another account. */
    @Volatile private var lastCode: String? = null
    /** Counts connects, so one failure is answered once however often it is broadcast. */
    @Volatile private var attempt = 0
    @Volatile private var answered = -1
    /** Between choosing the next account and its race starting: busy, not failed. */
    @Volatile private var swapping = false
    /** Accounts already tried since Connect was pressed - each one once. */
    private val tried: MutableSet<String> = java.util.Collections.synchronizedSet(mutableSetOf())

    /**
     * Every exit turned the account away: put the next account of the
     * provider that refused in use and connect again, the desktop's
     * _next_account. Only where "Try the next account" is on, only with a
     * spare that can be used without typing anything, and each account once
     * per press of Connect. True when another attempt is under way.
     *
     * Which provider refused is in the core's sentence ("... of 6 Windscribe
     * exits ..."). A place that refused while the rest of the fleet took the
     * account is "place-refused" instead, and swaps nothing.
     */
    private fun failOver(why: String): Boolean {
        val code = lastCode ?: return false
        val who = PROVIDERS.filter {
            why.contains(Accounts.title(it)) && providerOn(it) && (_failover.value[it] ?: true)
        }
        for (provider in who) {
            val current = Accounts.active(app, provider) ?: continue
            tried.add(current.optString("id"))
            val spare = Accounts.spares(app, provider, tried.toSet()).firstOrNull { fitsFleet(it) } ?: continue
            tried.add(spare.optString("id"))
            swapping = true
            scope.launch {
                Accounts.activate(app, spare.optString("id"))
                forget()
                refreshAccounts()
                _events.tryEmit("${nameOf(current)} was turned away by every exit. " +
                    "Trying ${nameOf(spare)}.")
                val r = try { start(code) } catch (e: Exception) { Said.no(e.message ?: e.toString()) }
                swapping = false
                if (!r.ok) {
                    _events.tryEmit(r.text)
                    readService()
                }
            }
            return true
        }
        return false
    }

    private fun nameOf(a: org.json.JSONObject) = a.optString("label").ifEmpty { a.optString("username") }

    /**
     * A Windscribe spare whose plan is on the other list's servers from the
     * ones on the phone would be turned away by every one of them; trying it
     * costs a whole race. One nothing is known about is tried.
     */
    private fun fitsFleet(a: org.json.JSONObject): Boolean {
        if (a.optString("provider") != Accounts.WINDSCRIBE) return true
        val plan = a.optJSONObject("plan") ?: return true
        val tier = try { Relay.windscribeFleetTier() } catch (e: Exception) { return true }
        return tier.isEmpty() || (if (Accounts.isFree(plan)) "free" else "pro") == tier
    }

    /** When Windscribe was last asked why every server refused, in ms. */
    @Volatile private var limitAskedAt = 0L

    /**
     * The core's word for why, with the one thing it cannot know put in.
     *
     * Every exit refusing a Windscribe account looks the same from the exits,
     * whether the password is wrong or the free month is used up - the proxy
     * answers 407 either way. Windscribe's API can tell them apart, so a
     * refusal is turned into "windscribe-limit: <why>" when the account in
     * use is past its allowance: as it was last described, and asked again
     * in the background (once a minute at most), which repaints this.
     */
    private fun whyFailed(why: String): String {
        if (!why.startsWith("credentials-refused")) return why
        if (Accounts.active(app, Accounts.WINDSCRIBE) == null) return why
        val plan = Accounts.activePlan(app, Accounts.WINDSCRIBE)
        val now = System.currentTimeMillis()
        if (now - limitAskedAt > 60_000) {
            limitAskedAt = now
            scope.launch(io) {
                val fresh = Providers.checkPlan(app)
                if (fresh != null && Accounts.liveLimit(fresh) != Accounts.liveLimit(plan)) {
                    refreshAccounts()
                    readService()
                }
            }
        }
        val limit = Accounts.liveLimit(plan)
        if (limit.isEmpty()) return why
        Log.w(RelayVpnService.TAG, "windscribe-limit: $limit")
        return "windscribe-limit: $limit"
    }

    // -- addresses ----------------------------------------------------------------

    /** The address this phone has without the tunnel. Asked once, on the way up. */
    fun whoami() {
        scope.launch {
            val json = try { Relay.whereAmIJSON(8000L) } catch (e: Exception) { "{}" }
            _realIp.value = parsePlace(json)
            _realIpAsked.value = true
        }
    }

    @Volatile private var seenFor = ""

    /**
     * Ask, through the tunnel, where the traffic really comes out.
     *
     * Once per exit, with the winning exit's own provider credential - the
     * other provider's is refused and would read as an exit that cannot say
     * where it is. An empty answer is not remembered, so one timeout does not
     * stick for the life of the tunnel.
     */
    private fun startSeenAs() {
        val addr = RelayVpnService.exitAddress
        val name = RelayVpnService.exitName
        if (addr.isEmpty() || seenFor == addr) return
        val exitProvider = RelayVpnService.exitProvider.ifEmpty { Accounts.SURFSHARK }
        val creds = credentials(exitProvider) ?: credentials(Accounts.SURFSHARK)
        seenFor = addr
        _seen.value = null
        _seenFailed.value = false
        scope.launch {
            val json = try {
                // The user's own server: asked through the tunnel that is up,
                // because a server is not a provider exit to rebuild.
                if (RelayVpnService.exitProvider.isEmpty()) Relay.seenAsLiveJSON(20000L)
                else if (creds == null) "{}"
                else Relay.seenAsForJSON(exitProvider, addr, name, creds.first, creds.second, 20000L)
            } catch (e: Exception) {
                "{}"
            }
            val place = parsePlace(json)
            if (RelayVpnService.exitAddress != addr) return@launch
            if (place == null) {
                seenFor = ""
                _seenFailed.value = true
            } else {
                _seen.value = place
                try {
                    app.startService(Intent(app, RelayVpnService::class.java)
                        .setAction(RelayVpnService.ACTION_SEEN)
                        .putExtra(RelayVpnService.EXTRA_SEEN_COUNTRY, place.country))
                } catch (e: Exception) {
                    // The notification keeps the claimed country; nothing else depends on it.
                    Log.w(RelayVpnService.TAG, "seen: ${e.message}")
                }
            }
        }
    }

    // -- the meter ------------------------------------------------------------------

    private var meterJob: Job? = null
    private var lastAt = 0L
    private var lastUp = 0L
    private var lastDown = 0L

    /**
     * Once a second while a window is showing, and not at all otherwise. A
     * tunnel with nobody looking should spend its battery on traffic, not on
     * counting it.
     */
    fun meter(on: Boolean) {
        meterJob?.cancel()
        if (!on) return
        meterJob = scope.launch {
            while (isActive) {
                _traffic.value = readTraffic()
                delay(1000)
            }
        }
    }

    /**
     * Summed from the same rows the log sheet lists, so the two never
     * disagree - minus the rows split tunnelling took around the exit. They
     * stay in the list, marked, but they are the line's bytes and not the
     * exit's, and the meter is how much of the exit has been used.
     */
    private fun readTraffic(): Traffic {
        var up = 0L
        var down = 0L
        var open = 0
        for (r in parseHosts(RelayVpnService.hostsJSON())) {
            open += r.live
            if (r.direct) continue
            up += r.up
            down += r.down
        }
        val now = System.nanoTime()
        val seconds = if (lastAt == 0L) 0.0 else (now - lastAt) / 1e9
        val upRate = if (seconds > 0.05) ((up - lastUp) / seconds).toLong() else 0L
        val downRate = if (seconds > 0.05) ((down - lastDown) / seconds).toLong() else 0L
        lastAt = now
        lastUp = up
        lastDown = down
        return Traffic(
            live = RelayVpnService.exitAddress.isNotEmpty(),
            up = up, down = down,
            upRate = maxOf(0L, upRate), downRate = maxOf(0L, downRate),
            open = open,
        )
    }

    suspend fun hosts(): List<HostRow> = withContext(io) { parseHosts(RelayVpnService.hostsJSON()) }

    // -- the catalogue -----------------------------------------------------------
    //
    // One client, built once and kept, rather than a fresh scan per question.
    // Built with both providers' credentials, because the reach test asks the
    // exits a question and an exit asked without its credential says no.

    private var cat: Client? = null

    @Synchronized
    private fun catalogue(): Client {
        cat?.let { return it }
        val c = Relay.newClient("", "")
        // Only the providers that are on: one switched off has no exits in
        // the list and none in a race.
        for (name in PROVIDERS) {
            usable(name)?.let { (user, password) -> c.setCredentials(name, user, password) }
        }
        try {
            c.load()
        } catch (e: Exception) {
            // An empty folder is a phone nobody has put configs on yet, which
            // the window has a whole screen for.
            Log.i(RelayVpnService.TAG, "nothing to read yet: ${e.message}")
        }
        var only: List<String>? = null
        if (_source.value == "starred") {
            val files = starredFiles(c)
            if (files.isNotEmpty()) only = files.lines().filter { it.isNotBlank() }
        }
        if (PROVIDERS.any { !providerOn(it) }) {
            only = (only ?: c.everythingFiles().lines().filter { it.isNotBlank() })
                .filter { providerOn(providerOfFile(it)) }
        }
        if (only != null) {
            // Empty would read as "everything" to the core, so a name that
            // matches nothing stands for "nothing".
            try { c.setOnly(only.joinToString("\n").ifEmpty { NOTHING }) } catch (e: Exception) {
                Log.w(RelayVpnService.TAG, "narrowing: ${e.message}")
            }
        }
        cat = c
        return c
    }

    @Synchronized
    private fun forget() {
        cat = null
    }

    /** Re-read the folder and everything drawn from it. */
    suspend fun refreshList() = withContext(io) {
        forget()
        shareList = null
        val c = catalogue()
        _countries.value = parseCountries(try { c.countriesJSON() } catch (e: Exception) { "[]" })
        _serverCount.value = c.count().toInt()
        _sources.value = readSources(c)
        _cards.value = readCards()
        // Before loaded, never after: the window picks between the welcome and
        // the main screen the moment this flips, and with the accounts not yet
        // read it showed the welcome to a phone that was signed in, for a blink.
        readHasCredentials()
        _loaded.value = true
    }

    private fun starredFiles(c: Client): String = buildString {
        for (code in favouriteSet()) {
            val names = try { c.poolFiles(code) } catch (e: Exception) { "" }
            if (names.isNotBlank()) {
                if (isNotEmpty()) append('\n')
                append(names)
            }
        }
    }

    private fun counts(c: Client, files: String): JSONObject = try {
        JSONObject(c.countsJSON(files))
    } catch (e: Exception) {
        JSONObject()
    }

    /**
     * The pools worth offering: Everything, and Starred when it holds
     * something. counts("") means Everything, so an empty Starred is checked
     * by its names first - otherwise it comes back as the whole world.
     */
    private fun readSources(c: Client): List<Source> {
        val rows = mutableListOf<Source>()
        val all = counts(c, "")
        if (all.optInt("exits") > 0) {
            rows += Source("all", "Everything",
                "${all.optInt("exits")} exits · every folder the app reads", all.optInt("places"))
        }
        val names = starredFiles(c)
        val starred = if (names.isBlank()) JSONObject() else counts(c, names)
        if (favouriteSet().isNotEmpty() && starred.optInt("exits") > 0) {
            rows += Source("starred", "Starred",
                "${starred.optInt("exits")} exits · only the places you picked out",
                starred.optInt("places"))
        }
        if (rows.none { it.key == _source.value }) _source.value = "all"
        return rows
    }

    suspend fun setSource(key: String): Said = withContext(io) {
        if (key != "all" && key != "starred") return@withContext Said.no("There is nothing in that one.")
        if (key == "starred" && starredFiles(catalogue()).isBlank()) {
            return@withContext Said.no("There is nothing in that one.")
        }
        prefs.edit().putString("source", key).apply()
        _source.value = key
        refreshList()
        Said.OK
    }

    /** The individual exits behind a row: `fr`, `fr/par`, with or without `:provider`. */
    suspend fun exitsIn(code: String): List<Exit> = withContext(io) {
        parseExits(try { catalogue().exitsInJSON(code) } catch (e: Exception) { "{}" })
    }

    // -- every server, whatever the list shows ------------------------------------

    /**
     * Every pinned server of both providers, for the export and multi
     * connection screens: read from a client of its own, because the list's
     * may be narrowed to the favourites, and what can be handed to another
     * phone is not about what this one is looking at. A config not pinned to
     * an address is left out - a phone given only the name would look it up
     * on a line that answers with the wrong one.
     */
    suspend fun everyServer(): List<PoolServer> = withContext(io) {
        val c = Relay.newClient("", "")
        try { c.load() } catch (e: Exception) { return@withContext emptyList() }
        val countries = parseCountries(try { c.countriesJSON() } catch (e: Exception) { "[]" })
        val timed = (cat?.let { k -> countries.associate { it.code to parseExits(try { k.exitsInJSON(it.code) } catch (e: Exception) { "{}" }) } }
            ?: emptyMap()).values.flatten().associateBy { it.file }
        countries.flatMap { country ->
            parseExits(try { c.exitsInJSON(country.code) } catch (e: Exception) { "{}" })
                .filter { it.ip.isNotEmpty() }
                // The times the list already has, where it has them.
                .map { e -> PoolServer(country.code, country.name, timed[e.file] ?: e) }
        }
            // One server pinned twice (two files, two timings) is one row:
            // the same address and the same name are the same way out.
            .distinctBy { it.exit.ip + "|" + it.exit.host }
            .sortedWith(compareBy({ it.countryName }, { it.exit.cityName.ifEmpty { it.exit.city } }, { it.exit.provider }))
    }

    /**
     * Export: the chosen servers as one sing-box profile. Straight, each with
     * its provider's login, dialled by the phone that imports it.
     *
     * [throughRelay]: each server becomes a Shadowsocks port on the user's
     * own server that leaves by it - set up through the server's API with the
     * key's API password (core ExportSlots), the desktop's "Through relay".
     * The file then holds one plain Shadowsocks node per server and no
     * provider login. Before a port is set, the server signs in to the exit
     * once with its account, so one it cannot reach, or an account the
     * provider turns away, is named instead of written into a file.
     *
     * Returns the file's text, or null and why; with the text, the second is
     * a note to show after it is saved (or "").
     */
    suspend fun exportText(files: List<String>, throughRelay: Boolean = false): Pair<String?, String> = withContext(io) {
        val domain = prefs.getString("tunnelDomain", "").orEmpty()
        if (throughRelay) {
            if (domain.isEmpty()) {
                return@withContext null to "No relay key is saved. Add one in Settings → Upstream relay server."
            }
            if (!hasSs()) return@withContext null to NO_SS
        }
        val pool = everyServer().associateBy { it.exit.file }
        val servers = mutableListOf<PhoneExport.Server>()
        val exits = JSONArray()
        for (f in files.distinct()) {
            val p = pool[f] ?: return@withContext null to "$f is no longer in the list. Open the screen again."
            if (p.exit.provider == Accounts.FIREFOX) {
                // Its pass is a bearer token renewed every few minutes; a
                // phone's file can only hold a login sent as Basic.
                return@withContext null to "${p.exit.host} is Firefox VPN, which can't be put in a phone's " +
                    "file: its pass runs out in minutes. Leave it out."
            }
            val (user, password) = credentials(p.exit.provider)
                ?: return@withContext null to "Sign in to ${Accounts.title(p.exit.provider)} first, in Accounts."
            servers += PhoneExport.Server(p.exit.ip, p.exit.host, user, password, proxyPortFor(p.exit.provider))
            exits.put(JSONObject().put("file", f).put("provider", p.exit.provider).put("ip", p.exit.ip)
                .put("name", p.exit.host).put("user", user).put("password", password))
        }
        if (!throughRelay) {
            return@withContext try {
                PhoneExport.text(PhoneExport.build(servers)) to ""
            } catch (e: PhoneExport.Invalid) {
                null to (e.message ?: "Nothing was written.")
            }
        }
        if (servers.size > PhoneExport.MAX_SERVERS) {
            return@withContext null to "At most ${PhoneExport.MAX_SERVERS} servers in one file."
        }
        val cfg = relayConfig() ?: return@withContext null to "No relay key is saved. Add one in Settings → Upstream relay server."
        val api = prefs.getString("tunnelApiPassword", "").orEmpty()
        if (api.isEmpty()) {
            return@withContext null to "Your relay's key has no API password, so its ports can't be set. Save the key again."
        }
        val method = prefs.getString("tunnelSsMethod", "").orEmpty()
        val made = try {
            JSONObject(Relay.exportSlotsJSON(cfg, api, method,
                prefs.getString("tunnelSsPassword", "").orEmpty(),
                prefs.getInt("tunnelSsPort", 0).toLong(), exits.toString(), EXPORT_API_MS))
        } catch (e: Exception) {
            val why = (e.message ?: e.toString()).trim()
            return@withContext null to (why.replaceFirstChar { it.uppercase() }.trimEnd('.') + ".")
        }
        val ports = made.getJSONArray("slots").objects().associate { it.optString("file") to it.optInt("port") }
        val password = Relay.exportPassword(api)
        val slots = files.distinct().mapIndexed { i, f ->
            val s = servers[i]
            PhoneExport.Slot(PhoneExport.tagFor(s.name, s.ip), domain, ports[f] ?: 0, method, password)
        }
        if (slots.any { it.port <= 0 }) return@withContext null to "Your relay did not open a port for every server."
        try {
            PhoneExport.text(PhoneExport.buildSlots(slots)) to
                (if (made.optBoolean("persisted")) "" else
                    "Your relay could not save them, so they last until it restarts.")
        } catch (e: PhoneExport.Invalid) {
            null to (e.message ?: "Nothing was written.")
        }
    }

    /** Where a provider's exits take the proxy: NordVPN's on 89, Firefox's on 2499. */
    private fun proxyPortFor(provider: String) = when (provider) {
        Accounts.NORDVPN -> 89
        Accounts.FIREFOX -> 2499
        else -> 443
    }

    // -- multi connection ------------------------------------------------------------
    //
    // Several servers at once, each on 127.0.0.1:<port>, with nothing routed
    // into them: an app on this phone told that port goes out by that server
    // and everything else is left alone. The ports run in the Go core, in
    // this process; PortsService keeps the process alive while any is open.

    private val _multi = MutableStateFlow(readSlots())
    val multi: StateFlow<List<MultiSlot>> = _multi.asStateFlow()
    private val _multiLive = MutableStateFlow<Map<Int, MultiLive>>(emptyMap())
    val multiLive: StateFlow<Map<Int, MultiLive>> = _multiLive.asStateFlow()
    private val multiErrors = java.util.concurrent.ConcurrentHashMap<Int, String>()

    private fun readSlots(): List<MultiSlot> = try {
        val a = JSONArray(prefs.getString("multiSlots", "[]"))
        List(a.length()) { a.getJSONObject(it).let { o -> MultiSlot(o.getInt("port"), o.getString("file"), o.optBoolean("relay")) } }
    } catch (e: Exception) {
        emptyList()
    }

    private fun putSlots(slots: List<MultiSlot>) {
        val a = JSONArray()
        for (s in slots) a.put(JSONObject().put("port", s.port).put("file", s.file).put("relay", s.relay))
        prefs.edit().putString("multiSlots", a.toString()).apply()
        _multi.value = slots
    }

    /** Why a port will not do, or null: a range an app may listen on, and not one already spoken for. */
    private fun portProblem(port: Int, except: Int = -1): String? = when {
        port !in 1024..65535 -> "Use a port between 1024 and 65535."
        port != except && _multi.value.any { it.port == port } -> "Port $port is already in this list."
        port == _lanSharePort.value && _lanShare.value -> "Port $port is the Wi-Fi share's."
        else -> null
    }

    /**
     * Adds a server on the next free port from 9101, through the relay when
     * [relay] and a key is saved. Null when added, else why not.
     */
    fun multiAdd(file: String, relay: Boolean = false): String? {
        if (_multi.value.size >= PhoneExport.MAX_SERVERS) return "At most ${PhoneExport.MAX_SERVERS} at once."
        var port = 9101
        while (portProblem(port) != null) port++
        putSlots(_multi.value + MultiSlot(port, file, relay && _tunnel.value.ready))
        return null
    }

    /**
     * Sends one row through the relay server, or straight again. Only while
     * it is closed: an open port is holding its way to the exit. Null when
     * done, else why not.
     */
    fun multiSetRelay(port: Int, on: Boolean): String? {
        if (_multiLive.value[port]?.state == "on") return "Close it first."
        if (on && relayConfig() == null) return "Add your relay key first, in Settings → Upstream relay server."
        putSlots(_multi.value.map { if (it.port == port) it.copy(relay = on) else it })
        multiErrors.remove(port)
        readMulti()
        return null
    }

    /**
     * Closes the rows that go through the relay. Called when its key is
     * replaced or removed: each open one holds a way to the old server.
     */
    private fun stopRelayed() {
        val relayed = _multi.value.filter { it.relay }.map { it.port }
        if (relayed.isEmpty()) return
        for (port in relayed) {
            try { Relay.stopPortProxy(port.toLong()) } catch (e: Exception) { }
            multiErrors.remove(port)
        }
        readMulti()
    }

    /** Moves a row to another port; a running one is restarted there. Null when done, else why not. */
    suspend fun multiSetPort(old: Int, port: Int): String? {
        if (old == port) return null
        portProblem(port, except = old)?.let { return it }
        val running = _multiLive.value[old]?.state == "on"
        if (running) multiStop(old)
        putSlots(_multi.value.map { if (it.port == old) it.copy(port = port) else it })
        multiErrors.remove(old)
        return if (running) multiStart(port) else null
    }

    suspend fun multiRemove(port: Int) {
        multiStop(port)
        putSlots(_multi.value.filterNot { it.port == port })
        multiErrors.remove(port)
        refreshMulti()
    }

    /** Opens one port. Null when it is up, else why not, which the row shows too. */
    suspend fun multiStart(port: Int): String? = withContext(io) {
        val slot = _multi.value.firstOrNull { it.port == port } ?: return@withContext "That row is gone."
        val server = everyServer().firstOrNull { it.exit.file == slot.file }?.exit
        val why = when {
            server == null -> "This server is no longer in the list. Remove the row."
            else -> {
                val login = credentials(server.provider)
                if (login == null) {
                    "Sign in to ${Accounts.title(server.provider)} first, in Accounts."
                } else try {
                    if (slot.relay) {
                        val cfg = relayConfig()
                        if (cfg == null) {
                            "Add your relay key first, in Settings → Upstream relay server."
                        } else {
                            Relay.startPortProxyThrough(port.toLong(), server.ip, server.host, login.first, login.second, cfg)
                            null
                        }
                    } else {
                        Relay.startPortProxy(port.toLong(), server.ip, server.host, login.first, login.second)
                        null
                    }
                } catch (e: Exception) {
                    e.message ?: "It did not start."
                }
            }
        }
        if (why == null) multiErrors.remove(port) else multiErrors[port] = why
        readMulti()
        why
    }

    suspend fun multiStop(port: Int) = withContext(io) {
        try { Relay.stopPortProxy(port.toLong()) } catch (e: Exception) { }
        multiErrors.remove(port)
        readMulti()
    }

    suspend fun multiStopAll() = withContext(io) {
        try { Relay.stopAllPortProxies() } catch (e: Exception) { }
        multiErrors.clear()
        readMulti()
    }

    /** Asks the core which ports are open. Cheap; every second or two while the screen shows. */
    suspend fun refreshMulti() = withContext(io) { readMulti() }

    private fun readMulti() {
        val open = try {
            val a = JSONArray(Relay.portProxiesJSON())
            List(a.length()) { a.getJSONObject(it) }.associate { it.getInt("port") to it.getInt("clients") }
        } catch (e: Exception) {
            emptyMap()
        }
        _multiLive.value = _multi.value.associate { s ->
            s.port to when {
                s.port in open -> MultiLive("on", open[s.port] ?: 0)
                multiErrors.containsKey(s.port) -> MultiLive("failed", error = multiErrors[s.port].orEmpty())
                else -> MultiLive()
            }
        }
        // Kept alive while anything is open, and let go of when nothing is -
        // told only when the count changes, not on every refresh.
        if (open.size != keptFor) {
            keptFor = open.size
            com.erelay.relay.PortsService.keep(app, open.size)
        }
    }

    @Volatile private var keptFor = 0

    /** Written to where Android's file picker said. */
    suspend fun writeExport(uri: android.net.Uri, text: String): Said = withContext(io) {
        try {
            app.contentResolver.openOutputStream(uri, "wt")?.use { it.write(text.toByteArray()) }
                ?: return@withContext Said.no("Android did not open the file.")
            Said.OK
        } catch (e: Exception) {
            Said.no("It could not be written: ${e.message}")
        }
    }

    /** A copy in the app's own cache, for the share sheet to hand to another app. */
    suspend fun exportForSharing(name: String, text: String): java.io.File = withContext(io) {
        val dir = java.io.File(app.cacheDir, "exports").apply { mkdirs() }
        dir.listFiles()?.forEach { it.delete() }
        java.io.File(dir, "$name.json").apply { writeText(text) }
    }

    /**
     * What each provider's card says: exits, an account, and configs waiting
     * to be pinned - asked in that order by the card's one button.
     */
    private fun readCards(): Map<String, ProviderCard> {
        var surfshark = 0
        var windscribe = 0
        var nordvpn = 0
        var firefox = 0
        for (name in AppFiles.pinned(app).list() ?: emptyArray()) {
            if (!name.endsWith(".ovpn")) continue
            when {
                name.contains(".ws.") -> windscribe++
                name.contains(".nv.") -> nordvpn++
                name.contains(".fx.") -> firefox++
                else -> surfshark++
            }
        }
        val roster = _accounts.value
        return mapOf(
            Accounts.SURFSHARK to ProviderCard(
                servers = surfshark,
                account = roster.any { it.provider == Accounts.SURFSHARK && it.signedIn },
                waiting = AppFiles.waiting(AppFiles.configs(app), ".prod."),
            ),
            Accounts.WINDSCRIBE to ProviderCard(
                servers = windscribe,
                account = roster.any { it.provider == Accounts.WINDSCRIBE && it.signedIn },
                waiting = AppFiles.waiting(AppFiles.windscribe(app), ".ws."),
            ),
            // NordVPN's configs are written already pinned, so nothing ever
            // waits in an inbox for it - its card never shows a "pin next".
            Accounts.NORDVPN to ProviderCard(
                servers = nordvpn,
                account = roster.any { it.provider == Accounts.NORDVPN && it.signedIn },
                waiting = 0,
            ),
            // Mozilla's are written already pinned too: one address a name.
            Accounts.FIREFOX to ProviderCard(
                servers = firefox,
                account = roster.any { it.provider == Accounts.FIREFOX && it.signedIn },
                waiting = 0,
            ),
        )
    }

    // -- small remembered things --------------------------------------------------

    private fun favouriteSet(): MutableSet<String> =
        (prefs.getStringSet("favourites", emptySet()) ?: emptySet()).toMutableSet()

    suspend fun toggleFavourite(code: String): Boolean = withContext(io) {
        val set = favouriteSet()
        val on = !set.remove(code)
        if (on) set.add(code)
        prefs.edit().putStringSet("favourites", set).apply()
        _favourites.value = set.toSet()
        // Starring changes what Starred holds, and may empty it.
        if (_source.value == "starred") refreshList()
        else _sources.value = readSources(catalogue())
        on
    }

    fun setSort(sort: Sort) {
        prefs.edit().putString("sortBy", sort.key).apply()
        _sort.value = sort
    }

    fun remember(code: String) {
        prefs.edit().putString("picked", code).apply()
        _picked.value = code
    }

    // -- the connection ------------------------------------------------------------

    /** Android's consent dialog, or null once it has been given. */
    fun consent(): Intent? = VpnService.prepare(app)

    fun consentRefused() = RelayVpnService.report(app, "failed: permission refused")

    /**
     * Android 13 hides every notification until the app is allowed to post
     * them - including the VPN's own, which is the only way to see the tunnel
     * with the window closed. Asked once, on the first connect; a no is a no.
     */
    fun shouldAskNotifications(): Boolean =
        android.os.Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(app, android.Manifest.permission.POST_NOTIFICATIONS) !=
            android.content.pm.PackageManager.PERMISSION_GRANTED &&
            !prefs.getBoolean("askedNotifications", false)

    fun askedNotifications() = prefs.edit().putBoolean("askedNotifications", true).apply()

    /**
     * Start the service toward [code]. The consent dialog has to have been
     * answered already - [consent] is the screen's job, because only an
     * Activity can show it.
     */
    /**
     * Whether the chosen way out has what it needs. Asked before Android's
     * consent dialog, so nobody grants a VPN to an app that then says it had
     * nothing to connect to.
     */
    fun ready(): Said = when (_way.value) {
        Way.PROVIDER -> when {
            AppFiles.count(AppFiles.pinned(app)) == 0 ->
                Said.no("No servers yet. Get them under Settings → Accounts, " +
                    "or import a folder of configs under Settings → Servers.")
            PROVIDERS.all { usable(it) == null } ->
                Said.no(if (PROVIDERS.all { credentials(it) == null })
                    "No account yet. Add one under Settings → Accounts."
                    else "The providers with an account are switched off. Turn one on under Settings → Accounts.")
            else -> Said.OK
        }
        else -> if (_tunnel.value.ready) Said.OK
            else Said.no("Set the domain and passwords under Settings → Your own tunnel first.")
    }

    fun connect(code: String): Said {
        // A press of Connect starts the accounts tried over again.
        tried.clear()
        return start(code)
    }

    private fun start(code: String): Said {
        ready().let { if (!it.ok) return it }
        val intent = Intent(app, RelayVpnService::class.java)
            .setAction(RelayVpnService.ACTION_START)
        val way = _way.value
        if (way == Way.PROVIDER) {
            // One is enough to start: the core drops the exits there is no
            // credential for and only refuses when that leaves nothing.
            //
            // Each provider's own, and only its own. Surfshark's slot used to
            // take Windscribe's login when there was no Surfshark account, so
            // every Surfshark exit was asked with the wrong one and refused -
            // hidden in a country race by the Windscribe exits beside it, and
            // the whole answer for a Surfshark city or server picked alone.
            val surfshark = usable(Accounts.SURFSHARK)
            val windscribe = usable(Accounts.WINDSCRIBE)
            val nordvpn = usable(Accounts.NORDVPN)
            val firefox = usable(Accounts.FIREFOX)
            if (surfshark == null && windscribe == null && nordvpn == null && firefox == null) {
                return Said.no("No account yet. Add one under Settings → Accounts.")
            }
            // The exact configs behind the row that was tapped, read off the
            // same catalogue that drew it. The service used to be handed only
            // the code and work the pool out again from a scan of its own -
            // through RaceIn, which for years knew country codes and nothing
            // else. A country always connected; a city ("de/ber"), a provider
            // ("fr:windscribe") or one server ("file:x.ovpn") raced nothing
            // whenever the two readings disagreed: a core built before RaceIn
            // learnt those shapes (nothing fails to link - the signature never
            // changed), or a city key worked out from notes that had moved on
            // since the list was drawn. Starred has always been sent this way;
            // now every pick is, so what is raced is what was on screen.
            val c = catalogue()
            val only = when {
                code != "auto" -> try { c.poolFiles(code) } catch (e: Exception) { "" }
                _source.value == "starred" -> starredFiles(c)
                // A provider switched off: "everything" is the rest.
                PROVIDERS.any { !providerOn(it) } -> c.everythingFiles().lines()
                    .filter { it.isNotBlank() && providerOn(providerOfFile(it)) }.joinToString("\n")
                else -> ""
            }.lines().filter { it.isNotBlank() && providerOn(providerOfFile(it)) }.joinToString("\n")
            if (only.isBlank() && PROVIDERS.any { !providerOn(it) }) {
                return Said.no("Nothing to connect through from the providers that are on. " +
                    "Turn the other one on under Settings → Accounts, or get its servers.")
            }
            if (code != "auto" && only.isBlank()) {
                return Said.no("Nothing is left behind that pick - its servers were re-pinned " +
                    "or set aside. Pick it again from the list.")
            }
            intent
                .putExtra(RelayVpnService.EXTRA_PROVIDER, "surfshark")
                .putExtra(RelayVpnService.EXTRA_USER, surfshark?.first.orEmpty())
                .putExtra(RelayVpnService.EXTRA_PASSWORD, surfshark?.second.orEmpty())
                .putExtra(RelayVpnService.EXTRA_CONFIG_DIR, AppFiles.pinned(app).absolutePath)
                .putExtra(RelayVpnService.EXTRA_COUNTRY, code)
            windscribe?.let { (user, password) ->
                intent.putExtra(RelayVpnService.EXTRA_WS_USER, user)
                    .putExtra(RelayVpnService.EXTRA_WS_PASSWORD, password)
            }
            nordvpn?.let { (user, password) ->
                intent.putExtra(RelayVpnService.EXTRA_NORD_USER, user)
                    .putExtra(RelayVpnService.EXTRA_NORD_PASSWORD, password)
            }
            // Only a signal that there is a Firefox account: the service buys
            // the pass itself, a moment before it is used, because the one in
            // the file may be nine minutes old.
            firefox?.let { (user, password) ->
                intent.putExtra(RelayVpnService.EXTRA_FX_USER, user)
                    .putExtra(RelayVpnService.EXTRA_FX_PASSWORD, password)
            }
            if (only.isNotBlank()) intent.putExtra(RelayVpnService.EXTRA_ONLY, only)
        } else {
            val domain = prefs.getString("tunnelDomain", "").orEmpty()
            val password = prefs.getString("tunnelPassword", "").orEmpty()
            intent
                .putExtra(RelayVpnService.EXTRA_PROVIDER, way.key)
                .putExtra(RelayVpnService.EXTRA_DOMAIN, domain)
                .putExtra(RelayVpnService.EXTRA_TUNNEL_PASSWORD, password)
                .putExtra(RelayVpnService.EXTRA_EDGES, prefs.getString("tunnelEdges", "").orEmpty())
                .putExtra(RelayVpnService.EXTRA_PIN, prefs.getString("tunnelPin", "").orEmpty())
            if (way == Way.SERVER_EXIT) {
                // The location picked, and every provider account on file:
                // the server leaves by that place's exit, opened with that
                // exit's own provider's credential, sent as it connects.
                intent
                    .putExtra(RelayVpnService.EXTRA_COUNTRY, code)
                    .putExtra(RelayVpnService.EXTRA_API_PASSWORD,
                        prefs.getString("tunnelApiPassword", "").orEmpty())
                credentials(Accounts.SURFSHARK)?.let { (user, password) ->
                    intent.putExtra(RelayVpnService.EXTRA_USER, user)
                        .putExtra(RelayVpnService.EXTRA_PASSWORD, password)
                }
                credentials(Accounts.WINDSCRIBE)?.let { (user, password) ->
                    intent.putExtra(RelayVpnService.EXTRA_WS_USER, user)
                        .putExtra(RelayVpnService.EXTRA_WS_PASSWORD, password)
                }
                // Its own: the server signs in to a NordVPN exit with the
                // NordVPN account, on its port 89.
                credentials(Accounts.NORDVPN)?.let { (user, password) ->
                    intent.putExtra(RelayVpnService.EXTRA_NORD_USER, user)
                        .putExtra(RelayVpnService.EXTRA_NORD_PASSWORD, password)
                }
            }
        }
        connecting = true
        lastCode = code
        attempt++
        // This one is built from the split as it is now.
        _splitPending.value = false
        _conn.update { it.copy(mode = Mode.BUSY, failure = null, asked = 0, total = 0) }
        ContextCompat.startForegroundService(app, intent)
        return Said.OK
    }

    fun disconnect() {
        connecting = false
        app.startService(Intent(app, RelayVpnService::class.java)
            .setAction(RelayVpnService.ACTION_STOP))
    }

    // -- reach tests and dead exits ---------------------------------------------------

    /**
     * Ask the exits behind one row whether they answer, and keep the verdicts.
     * One row at a time: a whole-folder run is where the line starts dropping
     * connections and the answers stop being about the exits.
     */
    fun testReach(code: String, timeoutMs: Long = 5000L, width: Long = 12L): Said {
        // Testing servers (the whole list) is a handshake and signs in to
        // nothing. A country's bolt is the real ping: it signs in, and only to
        // the exits found alive.
        val check = if (code == QUICK) "tls" else "login"
        // From the server, each exit has the Shadowsocks leg in front of it,
        // so the waits are a little longer - as on the desktop.
        val relayed = relayed()
        val wait = if (relayed) maxOf(timeoutMs, if (code == QUICK) 6000L else 8000L) else timeoutMs
        if (_reach.value.running) return Said.no("A test is already running.")
        if (otherVpn()) {
            return Said.no("Another VPN is on. Its tunnel would answer for every server - " +
                "turn it off first.")
        }
        val c = catalogue()
        val pool = try { c.poolFiles(code) } catch (e: Exception) { "" }
        if (pool.isBlank()) return Said.no("Nothing to test.")
        val total = pool.lines().count { it.isNotBlank() }
        _reach.value = ReachRun(code = code, total = total, running = true)
        scope.launch {
            // The real ping signs in, so a Firefox pass must be a live one.
            if (check == "login") {
                try { Providers.firefoxPass(app) } catch (e: Exception) { /* Firefox exits will say no */ }
            }
            var againFrom = 0
            val answer = try {
                JSONObject(c.testReach(code, wait, width, check, object : ReachProgress {
                    override fun onReach(payload: String) {
                        val p = try { JSONObject(payload) } catch (e: Exception) { return }
                        val phase = p.optString("phase")
                        val again = p.optInt("again", 0)
                        if (again > againFrom) againFrom = again
                        // A time is an answer: the country it is for goes to
                        // the head of the list (Picker), the latest first.
                        val country = p.optString("country")
                        val ms = p.optJSONObject("result")?.intOrNull("ms")
                        val lands = code == QUICK && phase == "pinging" && country.isNotEmpty() && ms != null
                        _reach.update {
                            val done = p.optInt("done", it.done)
                            val all = p.optInt("total", it.total)
                            val part = if (all > 0) done.toFloat() / all else 0f
                            // Three stages weighed by what they cost on a real
                            // line - about 35% pinging, 10% the second look,
                            // 55% handshakes - and never backwards.
                            val at = when {
                                again > 0 -> 0.35f + 0.10f * (1f - again.toFloat() / againFrom.coerceAtLeast(1))
                                phase == "pinging" -> 0.35f * part
                                else -> 0.45f + 0.55f * part
                            }
                            it.copy(done = done, total = all, phase = phase, again = again,
                                login = p.optBoolean("login", it.login),
                                progress = maxOf(it.progress, at.coerceIn(0f, 1f)),
                                landed = if (lands) listOf(country) + (it.landed - country) else it.landed,
                                landedMs = if (lands) it.landedMs + (country to ms!!) else it.landedMs)
                        }
                    }
                }))
            } catch (e: Exception) {
                JSONObject().put("ok", false).put("error", e.message ?: e.toString())
            }
            val said = when {
                !answer.optBoolean("ok") -> answer.optString("error", "The test did not run.").let {
                    if (it.startsWith("no credentials for ")) "No ${Accounts.title(it.removePrefix("no credentials for "))} account to test with - add one under " +
                        "Settings → Accounts." else it
                }
                answer.optBoolean("cancelled") -> "Stopped."
                code == QUICK -> "${answer.optInt("answered")} of ${answer.optInt("total")} servers alive" +
                    (if (answer.optBoolean("relay")) " from your relay." else ".")
                // Of every server in the test, not only the ones that answered a
                // ping - otherwise a city where nothing got through says "0 of 0".
                else -> answer.optInt("total").let { n ->
                    val from = if (answer.optBoolean("relay")) " from your relay." else "."
                    if (answer.optInt("answered") == 0) "None of the $n answered$from"
                    else "${answer.optInt("answered")} of $n answered$from"
                }
            }
            if (code == QUICK && answer.optBoolean("ok") && !answer.optBoolean("cancelled")) {
                val now = System.currentTimeMillis()
                prefs.edit().putLong(if (answer.optBoolean("relay")) "quickAtRelay" else "quickAt", now).apply()
                _quickAt.value = now
            }
            val finished = code == QUICK && answer.optBoolean("ok") && !answer.optBoolean("cancelled") &&
                answer.optInt("answered") > 0
            // The new times first, then the run marked over: the list lays
            // itself out again when a run ends (Picker), and laid out before
            // the times were in it took the old ones - the order only came
            // right after leaving the app and coming back.
            refreshList()
            // A whole run ends in the order it was for. Set before the run
            // is marked over, so the list moves once, into fastest first.
            if (finished && _sort.value != Sort.PING) setSort(Sort.PING)
            _reach.value = ReachRun(code = code, running = false, said = said,
                progress = if (finished) 1f else 0f,
                doneAt = if (finished) System.currentTimeMillis() else 0L,
                answered = if (finished) answer.optInt("answered") else 0)
            refreshDead()
        }
        return Said.OK
    }

    /**
     * Testing servers: which exits are alive on this line, over the whole
     * list. A ping and a TLS handshake each, nothing signed in to - so it can
     * be pressed as often as it is wanted and counts against no account. The
     * bolt on a country is its second half: the real ping, with the account,
     * and only to what this found alive.
     *
     * Only with the tunnel down. Through it, every exit would be timed from
     * wherever the tunnel comes out, which says nothing about this line.
     * From the relay it is asked through the server's own port, which the
     * tunnel does not carry - so connected is fine then.
     */
    fun quickTest(): Said {
        if ((_conn.value.mode == Mode.ON || _conn.value.mode == Mode.BUSY) && !relayed()) {
            return Said.no("Disconnect first: through the tunnel, the times would be the tunnel's.")
        }
        return testReach(QUICK, 3500L, 24L)
    }

    /**
     * Whether some other app's VPN carries this phone's traffic. Through it,
     * every server is answered by that tunnel - a whole list timed at 1 ms -
     * so nothing is timed while one is up. Relay's own tunnel does not count:
     * the core's probes are protected from it.
     */
    private fun otherVpn(): Boolean {
        if (_conn.value.mode == Mode.ON || _conn.value.mode == Mode.BUSY) return false
        val cm = app.getSystemService(ConnectivityManager::class.java) ?: return false
        return cm.allNetworks.any {
            cm.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
        }
    }

    fun cancelReach() {
        scope.launch { try { catalogue().cancelReach() } catch (e: Exception) { } }
    }

    suspend fun refreshDead() = withContext(io) {
        _dead.value = parseDead(try { catalogue().deadExitsJSON() } catch (e: Exception) { "{}" })
    }

    /** Move the dead ones out of the folders that were ticked. */
    suspend fun dropExits(folders: List<String>): Said = withContext(io) {
        val o = JSONObject(catalogue().dropExits(folders.joinToString("\n")))
        refreshList()
        refreshDead()
        if (o.optBoolean("ok")) Said(true, "Set ${o.optInt("moved")} aside.")
        else Said.no(o.optString("error", "Nothing was moved."))
    }

    suspend fun restoreDropped(tags: List<String>): Said = withContext(io) {
        val o = JSONObject(catalogue().restoreDropped(tags.joinToString("\n")))
        refreshList()
        refreshDead()
        if (o.optBoolean("ok")) Said(true, "Put ${o.optInt("back")} back.")
        else Said.no(o.optString("error", "Nothing came back."))
    }

    // -- importing -----------------------------------------------------------------

    /**
     * Configs, copied in from a folder somebody picked. A picked folder is a
     * content URI and the core wants a path, so they are copied into the
     * app's own folders, Surfshark and Windscribe each into its own pile.
     */
    suspend fun importTree(uri: Uri): Said = withContext(io) {
        val before = AppFiles.count(AppFiles.configs(app)) to AppFiles.count(AppFiles.windscribe(app))
        val got = Import.fromTree(app, uri)
        if (got.seen == 0) return@withContext Said.no("No .ovpn files in that folder.")
        val after = AppFiles.count(AppFiles.configs(app)) to AppFiles.count(AppFiles.windscribe(app))
        val folder = if (after.second - before.second > after.first - before.first)
            AppFiles.windscribe(app) else AppFiles.configs(app)
        Pin.rememberInbox(app, folder)
        refreshList()
        refreshPinPlan()
        Said(true, "Copied ${got.copied}" +
            (if (got.skipped > 0) ", ${got.skipped} already here" else "") + ".")
    }

    // -- accounts ----------------------------------------------------------------------

    private fun credentials(provider: String) = Accounts.credentials(app, provider)

    suspend fun refreshAccounts() = withContext(io) {
        _accounts.value = parseAccounts(Accounts.listing(app))
        readHasCredentials()
        _cards.value = readCards()
    }

    /**
     * Surfshark has no sign-in: the account is a service username and
     * password the exits check. An address in the username field is worth
     * naming, because every exit refuses it with the same silence as a wrong
     * password.
     */
    suspend fun addSurfshark(label: String, user: String, password: String): Said = withContext(io) {
        val username = user.trim()
        if (username.isEmpty()) return@withContext Said.no("Enter the username.")
        if (password.isEmpty()) return@withContext Said.no("Enter the password.")
        if (username.contains("@")) {
            return@withContext Said.no("That looks like your login email. Surfshark issues a " +
                "separate service username for manual setups - it is on the same page as " +
                "the config files.")
        }
        Accounts.put(app, Accounts.SURFSHARK, label.trim(), username, password = password)
        forget()
        refreshAccounts()
        Said.OK
    }

    private class Signin(val username: String, val password: String, val label: String)

    @Volatile private var pending: Signin? = null

    /**
     * Half one of a Windscribe sign-in: a token, and the puzzle when there is
     * one. Windscribe does not always ask for a puzzle - and then its own
     * client goes straight on to the login with the token alone, which is
     * what a null captcha here means. Refusing it ("sent no puzzle") was the
     * whole of the sign-in failing for those accounts.
     */
    suspend fun beginWindscribe(label: String, user: String, password: String):
        Pair<Said, Pair<String, Captcha?>?> = withContext(io) {
        val username = user.trim()
        if (username.isEmpty()) return@withContext Said.no("Enter the username.") to null
        if (password.isEmpty()) return@withContext Said.no("Enter the password.") to null
        val begun = Providers.begin(username, password)
        if (!begun.optBoolean("ok")) {
            return@withContext Said(false, begun.optString("error", "Windscribe did not answer."),
                begun.optInt("code")) to null
        }
        pending = Signin(username, password, label.trim())
        Said.OK to (begun.optString("token") to parseCaptcha(begun.optJSONObject("captcha")))
    }

    /**
     * Start again a sign-in that Windscribe answered with "two-factor code
     * needed". The name and password were kept for this; the token that
     * answer spent cannot be used twice, so this is a new one - and a new
     * puzzle, if they want one. Run only by the person pressing Continue.
     */
    suspend fun restartWindscribe(): Pair<Said, Pair<String, Captcha?>?> = withContext(io) {
        val waiting = pending ?: return@withContext Said.no(
            "Start the sign-in again - the first half of it has been forgotten.") to null
        val begun = Providers.begin(waiting.username, waiting.password)
        if (!begun.optBoolean("ok")) {
            pending = null
            return@withContext Said.no(begun.optString("error", "Windscribe did not answer.")) to null
        }
        Said.OK to (begun.optString("token") to parseCaptcha(begun.optJSONObject("captcha")))
    }

    /** Forget a sign-in left waiting for its two-factor code. */
    fun cancelWindscribe() { pending = null }

    /**
     * Half two, sent the moment the puzzle is released - or at once, when
     * there was none. One attempt: a token is spent whether the answer was
     * right or not, and asking again with it is how an account gets
     * rate-limited - so the pending sign-in is dropped, unless what was
     * missing is a two-factor code (1340, 1341): then the password was right,
     * and it is kept for [restartWindscribe]. The [Said] carries the code.
     */
    suspend fun finishWindscribe(
        token: String, solution: String, trailX: List<Int>, trailY: List<Int>, code2fa: String,
    ): Said = withContext(io) {
        val waiting = pending ?: return@withContext Said.no(
            "Start the sign-in again - the first half of it has been forgotten.")
        var keep = false
        try {
            val out = Providers.signIn(app, waiting.username, waiting.password, waiting.label,
                token, solution, trailX.joinToString(","), trailY.joinToString(","),
                code2fa.filterNot { it.isWhitespace() })
            if (!out.optBoolean("ok")) {
                val code = out.optInt("code")
                keep = code == WS_NEED_2FA || code == WS_BAD_2FA
                Said(false, out.optString("error").ifEmpty { "Windscribe said no." }, code)
            } else {
                forget()
                refreshAccounts()
                // Free or Pro decides which servers it gets; a used-up month
                // is worth saying now rather than at the first Connect.
                // Signed in either way, so ok either way; the text says it.
                val limit = out.optString("limit")
                val usage = out.optString("usage")
                Said(true, when {
                    limit.isNotEmpty() -> "Signed in to Windscribe. $limit"
                    usage.isNotEmpty() -> "Signed in to Windscribe ($usage). Now get its servers."
                    else -> ""
                })
            }
        } finally {
            if (!keep) pending = null
        }
    }

    /**
     * Start a NordVPN sign-in: the page the window opens, and the attempt +
     * verifier [finishNord] will need. NordVPN takes no email and password
     * from anything but its own pages, so the person signs in there - this
     * app only opens the window and reads the token it comes back with.
     */
    suspend fun beginNord(): Pair<Said, NordLogin?> = withContext(io) {
        val begun = Providers.nordBegin()
        if (!begun.optBoolean("ok")) {
            return@withContext Said(false, begun.optString("error", "NordVPN did not answer."),
                begun.optInt("code")) to null
        }
        Said.OK to NordLogin(
            begun.optString("url"), begun.optString("attempt"), begun.optString("verifier"))
    }

    /**
     * Points the sign-in page at the connection that is up, so someone who
     * cannot reach NordVPN can sign in through the Relay they already have
     * running. False when nothing is connected (or this WebView cannot be
     * redirected): the page then loads on the line, as it always did.
     */
    suspend fun lendPageProxy(): Boolean = PageProxy.lend()

    /**
     * Ends [lendPageProxy]. Run on the core's own scope: it is called as the
     * window leaves the screen, and a scope tied to the window would be
     * cancelled before the proxy was taken back.
     */
    fun returnPageProxy() { scope.launch { PageProxy.giveBack() } }

    /**
     * The exchange token out of wherever the window landed - its address, the
     * Continue button's nordvpn:// link, or the token alone. Empty when there
     * is none yet, which is how the window knows the sign-in is not done.
     */
    fun nordExchange(text: String): String = Providers.nordExchange(text)

    /**
     * Finish a NordVPN sign-in the window began: the exchange token becomes
     * the service credential, kept as the account, and its servers are
     * fetched at once so there is something to connect through.
     */
    suspend fun finishNord(login: NordLogin, exchangeToken: String): Said = withContext(io) {
        if (exchangeToken.isEmpty()) return@withContext Said.no(
            "The sign-in window did not come back with a token. Try again.")
        val out = Providers.nordComplete(app, login.attempt, login.verifier, exchangeToken)
        if (!out.optBoolean("ok")) {
            return@withContext Said(false, out.optString("error").ifEmpty { "NordVPN said no." },
                out.optInt("code"))
        }
        forget()
        refreshAccounts()
        val fetching = accountAdded(Accounts.NORDVPN)
        Said(true, if (fetching) "Signed in to NordVPN. Getting its servers." else "Signed in to NordVPN.")
    }

    // -- Firefox VPN ---------------------------------------------------------------

    /**
     * Mozilla's sign-in page has no token in an address to catch, so the
     * window reads what the page keeps in its own storage. [storage] is that
     * text; the answer says whether it holds an account yet, and whether
     * Mozilla has confirmed it (the page keeps asking for an emailed code
     * after it has already stored the session).
     */
    fun firefoxSession(storage: String): JSONObject = Providers.firefoxSessionFrom(storage)

    /**
     * Finish a Firefox sign-in the window began: the session token becomes
     * the refresh token that is kept, and the servers are fetched at once.
     */
    suspend fun finishFirefox(session: String, email: String): Said = withContext(io) {
        if (session.isEmpty()) return@withContext Said.no(
            "The sign-in window did not come back with an account. Try again.")
        val out = Providers.firefoxComplete(app, session, email)
        if (!out.optBoolean("ok")) {
            return@withContext Said(false, out.optString("error").ifEmpty { "Mozilla said no." },
                out.optInt("code"))
        }
        forget()
        refreshAccounts()
        val fetching = accountAdded(Accounts.FIREFOX)
        Said(true, if (fetching) "Signed in to Firefox VPN. Getting its servers." else "Signed in to Firefox VPN.")
    }

    /**
     * Mozilla's fleet: 33 servers, one per country, each written already
     * pinned. A server Mozilla no longer lists is taken away.
     */
    suspend fun firefoxServers(): Said = withContext(io) {
        val o = Providers.firefox()
        if (!o.optBoolean("ok")) return@withContext Said.no(o.optString("error", "Mozilla did not answer."))
        refreshList()
        refreshPinPlan()
        val written = o.optInt("written")
        val removed = o.optInt("removed")
        val lost = o.optInt("unresolved")
        Said(true, "${o.optInt("total")} servers ready" +
            (if (written > 0) ", $written new" else "") +
            (if (removed > 0) "; $removed no longer listed were taken away" else "") +
            (if (lost > 0) "; $lost could not be looked up from here - connect Relay and try again" else "") +
            ".")
    }

    suspend fun useAccount(id: String): Said = withContext(io) {
        val a = Accounts.activate(app, id) ?: return@withContext Said.no("No such account.")
        forget()
        refreshAccounts()
        // A free account put in use over a Pro one's servers, or the other
        // way round: those servers turn it away, so its own list is fetched.
        val plan = a.optJSONObject("plan")
        if (a.optString("provider") == Accounts.WINDSCRIBE && plan != null &&
            (if (Accounts.isFree(plan)) "free" else "pro") != Relay.windscribeFleetTier()
        ) scope.launch { prepareServers(Accounts.WINDSCRIBE) }
        val limit = Accounts.liveLimit(plan)
        Said(limit.isEmpty(), "Using ${a.optString("label")}." +
            (if (limit.isNotEmpty()) " $limit" else ""))
    }

    /** The configs stay: they cost nothing and are worth having if it comes back. */
    suspend fun removeAccount(id: String): Said = withContext(io) {
        Accounts.remove(app, id) ?: return@withContext Said.no("No such account.")
        forget()
        refreshAccounts()
        Said.OK
    }

    suspend fun windscribeRefresh(): Said = withContext(io) {
        val o = Providers.refresh(app)
        forget()
        if (!o.optBoolean("ok")) return@withContext Said.no(o.optString("error"))
        refreshAccounts()
        // Gone free or gone Pro since the servers were fetched: its own list.
        if (o.optBoolean("refetch")) scope.launch { prepareServers(Accounts.WINDSCRIBE) }
        val limit = o.optString("limit")
        val usage = o.optString("usage")
        when {
            limit.isNotEmpty() -> Said(false, limit)
            usage.isNotEmpty() -> Said(true, "Fresh credential - $usage.")
            else -> Said(true, "Fresh credential.")
        }
    }

    // -- providers' server lists --------------------------------------------------------

    /** Surfshark's published fleet; public, so no sign-in involved. */
    suspend fun surfsharkServers(): Said = withContext(io) {
        val o = Providers.surfshark()
        if (!o.optBoolean("ok")) return@withContext Said.no(o.optString("error", "Surfshark did not answer."))
        Pin.rememberInbox(app, AppFiles.configs(app))
        refreshList()
        refreshPinPlan()
        Said(true, "${o.optInt("added")} new, ${o.optInt("total")} in all. Pin them next.")
    }

    /**
     * Windscribe's fleet for the account in use: the free list for a free
     * account, the Pro list otherwise. They are different machines - a free
     * account given the Pro list is refused by every one of them - so this is
     * not a preference. [freeOnly] overrides it; null asks the account, as
     * Windscribe described it last (asked again here, where it answers).
     */
    suspend fun windscribeServers(freeOnly: Boolean? = null): Said = withContext(io) {
        val free = freeOnly ?: Accounts.isFree(
            Providers.checkPlan(app) ?: Accounts.activePlan(app, Accounts.WINDSCRIBE))
        val o = Providers.windscribe(free)
        if (!o.optBoolean("ok")) return@withContext Said.no(o.optString("error", "Windscribe did not answer."))
        Pin.rememberInbox(app, AppFiles.windscribe(app))
        refreshList()
        refreshPinPlan()
        val pruned = o.optInt("pruned")
        Said(true, "${o.optInt("written")} written" +
            (if (free) " - the free servers, for a free account" else "") +
            (if (pruned > 0) "; $pruned this account cannot use were taken away" else "") +
            ". Pin them next.")
    }

    /**
     * NordVPN's fleet for the account in use. Its list carries each server's
     * own address, so the configs are written already pinned, straight into
     * the folder the race reads - there is nothing to pin after this, and a
     * server Nord no longer lists is taken away.
     */
    suspend fun nordServers(): Said = withContext(io) {
        val o = Providers.nordvpn(_nordPerCity.value)
        if (!o.optBoolean("ok")) return@withContext Said.no(o.optString("error", "NordVPN did not answer."))
        refreshList()
        refreshPinPlan()
        val written = o.optInt("written")
        val removed = o.optInt("removed")
        Said(true, "${o.optInt("total")} servers ready" +
            (if (written > 0) ", $written new" else "") +
            (if (removed > 0) "; $removed no longer listed were taken away" else "") + ".")
    }

    // -- pinning ---------------------------------------------------------------------

    suspend fun refreshPinPlan() = withContext(io) {
        _pinPlan.value = parsePinPlan(Pin.plan(app))
    }

    suspend fun setPinRoute(route: String? = null, maxIps: Int? = null, test: Boolean? = null) =
        withContext(io) { _pinPlan.value = parsePinPlan(Pin.setRoute(app, route, maxIps, test)) }

    /**
     * Surfshark's and Windscribe's servers the way NordVPN's come: the list
     * fetched and pinned in one go, and the answer is how many are ready.
     * The desktop's _quick_pin. The pin asks no connection test of each
     * address (Testing servers says which answer) and resolves each name from
     * several DNS-over-HTTPS sources until it has Addresses per server -
     * Windscribe's names have one fixed address each, so one is asked for.
     * Additive: an address already pinned is kept, not written again.
     */
    suspend fun quickServers(provider: String): Said {
        val got = if (provider == Accounts.SURFSHARK) surfsharkServers() else windscribeServers()
        if (!got.ok) return got
        val aimed = pinFor(provider)
        if (!aimed.ok) return aimed
        val started = startPin(test = false, maxIPs = quickPerHost(provider))
        if (!started.ok) return started
        pinRun.first { !it.running }
        refreshList()
        val ready = _cards.value[provider]?.servers ?: 0
        return if (ready > 0) Said(true, "$ready servers ready.")
        else Said.no(_pinRun.value.finished.ifEmpty { "No address came back for any of them. Try again in a moment." })
    }

    /** Addresses a quick pin asks for each name: one for Windscribe, the setting otherwise. */
    private fun quickPerHost(provider: String): Int? = if (provider == Accounts.WINDSCRIBE) 1 else null

    suspend fun pinFor(provider: String): Said = withContext(io) {
        val o = Pin.forProvider(app, provider)
        if (!o.optBoolean("ok")) return@withContext Said.no(o.optString("error"))
        _pinPlan.value = parsePinPlan(o)
        Said.OK
    }

    /**
     * Start a run. Everything after this arrives as the core's events, which
     * are folded into [pinRun] as they land.
     */
    fun startPin(route: String? = null, test: Boolean? = null, maxIPs: Int? = null): Said {
        if (_pinRun.value.running) return Said.no("Already pinning.")
        val o = Pin.start(app, route, test, maxIPs) { payload -> onPin(payload) }
        if (!o.optBoolean("ok")) {
            val noTunnel = o.optJSONArray("blockers").objects().any { it.optString("kind") == "no-proxy" }
            return if (noTunnel) Said(false, "The tunnel pinning is set to go through is not up, " +
                "so nothing can be looked up through it.", Said.NO_TUNNEL)
            else Said.no(o.optString("error", "Could not start."))
        }
        _pinRun.value = PinRun(running = true, phase = "starting", total = o.optInt("total"))
        return Said.OK
    }

    fun cancelPin() { Pin.cancel() }

    private fun onPin(payload: String) {
        val p = try { JSONObject(payload) } catch (e: Exception) { return }
        when (p.optString("phase")) {
            "result" -> _pinRun.update {
                val outcome = p.optString("outcome")
                it.copy(phase = "result", done = p.optInt("done", it.done),
                    total = p.optInt("total", it.total),
                    reachable = it.reachable +
                        if (outcome == "reachable" || outcome == "written") 1 else 0,
                    unreachable = it.unreachable + if (outcome == "unreachable") 1 else 0,
                    last = listOf(p.optString("name"), p.optString("ip")).filter { s -> s.isNotEmpty() }
                        .joinToString("  "))
            }
            "forged" -> _pinRun.update { it.copy(forged = it.forged + 1,
                last = "${p.optString("host")} answered with a forged address") }
            "finished" -> {
                val said = when {
                    p.optString("error").isNotEmpty() -> p.optString("error")
                    p.optBoolean("cancelled") -> "Stopped after ${p.optInt("written")} written."
                    else -> "${p.optInt("written")} pinned, ${p.optInt("unreachable")} unreachable, " +
                        "${p.optInt("skipped")} skipped."
                }
                _pinRun.update { it.copy(running = false, phase = "finished", finished = said) }
                scope.launch { refreshList(); refreshPinPlan() }
            }
            else -> _pinRun.update { it.copy(phase = p.optString("phase"),
                total = p.optInt("total", it.total)) }
        }
    }

    // -- the user's own server --------------------------------------------------------

    private fun edgeList(): List<String> =
        prefs.getString("tunnelEdges", "").orEmpty().lines().map { it.trim() }.filter { it.isNotEmpty() }

    /**
     * Where the server takes TLS. 443 unless its key said otherwise, and 443
     * for an install that predates the setting - the pref is simply missing.
     */
    private fun tunnelPort(): Long = prefs.getInt("tunnelPort", 443).toLong()

    private fun hasSs() = !prefs.getString("tunnelSsPassword", "").isNullOrEmpty()

    private fun viaSs() = hasSs() && prefs.getString("tunnelTransport", "") == "ss"

    private fun readTunnel() = TunnelPlan(
        domain = prefs.getString("tunnelDomain", "").orEmpty(),
        hasPassword = !prefs.getString("tunnelPassword", "").isNullOrEmpty(),
        hasApiPassword = !prefs.getString("tunnelApiPassword", "").isNullOrEmpty(),
        edges = edgeList(),
        pin = prefs.getString("tunnelPin", "").orEmpty(),
        transport = if (viaSs()) "ss" else "ws",
        hasSs = hasSs(),
        ssPort = prefs.getInt("tunnelSsPort", 0),
    )

    /**
     * Sets the whole server up from the key its installer printed: server,
     * both passwords, the certificate pin and - when the server offers it -
     * Shadowsocks, which then becomes the way in. Everything is replaced,
     * because a key is one server's complete description and half of it
     * mixed with what was there before is a server that exists nowhere.
     */
    suspend fun importKey(text: String): Said = withContext(io) {
        if (RelayVpnService.exitAddress.isNotEmpty() && _way.value != Way.PROVIDER) {
            return@withContext Said.no("Disconnect first - the tunnel is carrying the connection right now.")
        }
        val key = try {
            JSONObject(Relay.parseKey(text))
        } catch (e: Exception) {
            return@withContext Said.no(e.message ?: "That key could not be read.")
        }
        val ss = key.optJSONObject("ss")
        // The locations kept for other devices: an id their links are made
        // from, and how many. A key from an older installer has neither, and
        // then the share screen says to run the installer again.
        val shared = key.optJSONObject("export")?.takeIf { it.optString("id").isNotEmpty() }
        val exportId = shared?.optString("id").orEmpty()
        // Links made for another server - or for this one before it was
        // installed again, with new ids - no longer open anything.
        val stale = key.optString("host") != prefs.getString("tunnelDomain", "") ||
            exportId != prefs.getString("tunnelExportId", "") ||
            key.optInt("port", 443) != prefs.getInt("tunnelPort", 443)
        prefs.edit().apply {
            if (shared != null) {
                putString("tunnelExportId", exportId)
                putInt("tunnelExportSlots", shared.optInt("slots"))
            } else {
                remove("tunnelExportId"); remove("tunnelExportSlots")
            }
            if (stale) remove("exportLast")
            putString("tunnelDomain", key.optString("host"))
            putString("tunnelPassword", key.optString("password"))
            putString("tunnelApiPassword", key.optString("apiPassword"))
            // The key's pin is the server's own word for its certificate, so
            // even the first connection is checked against it.
            putString("tunnelPin", key.optString("pin"))
            // Always written, so a key with no port (443) cannot inherit the
            // port of whichever server was pasted before it.
            putInt("tunnelPort", key.optInt("port", 443))
            remove("tunnelEdges")
            if (ss != null) {
                putString("tunnelSsMethod", ss.optString("method"))
                putString("tunnelSsPassword", ss.optString("password"))
                putInt("tunnelSsPort", ss.optInt("port"))
                putInt("tunnelSsExitPort", ss.optInt("exitPort"))
                putString("tunnelTransport", "ss")
            } else {
                remove("tunnelSsMethod"); remove("tunnelSsPassword")
                remove("tunnelSsPort"); remove("tunnelSsExitPort")
                putString("tunnelTransport", "ws")
            }
        }.apply()
        stopRelayed()
        _tunnel.value = readTunnel()
        _export.update { readExport(it) }
        Said(true, "Set up for ${key.optString("host")}" +
            (if (ss != null) ", over Shadowsocks" else "") + ". Press Test to check it carries.")
    }

    /** Shadowsocks or the WebSocket, for a server whose key offered both. */
    fun setTunnelTransport(transport: String): Said {
        if (transport == "ss" && !hasSs()) return Said.no("This server's key had no Shadowsocks.")
        if (RelayVpnService.exitAddress.isNotEmpty() && _way.value != Way.PROVIDER) {
            return Said.no("Disconnect first - the tunnel is carrying the connection right now.")
        }
        prefs.edit().putString("tunnelTransport", if (transport == "ss") "ss" else "ws").apply()
        _tunnel.value = readTunnel()
        return Said(true, if (transport == "ss") "Straight to the server over Shadowsocks."
            else "Through the WebSocket, as before.")
    }

    /**
     * The relay server's way that leaves at the server, for reaching an exit
     * through it: Multi connection's relay rows. Shadowsocks when that is the
     * way in, the WebSocket otherwise. Null with no key saved.
     */
    private fun relayConfig(): relay.ServerConfig? {
        val domain = prefs.getString("tunnelDomain", "").orEmpty()
        val password = prefs.getString("tunnelPassword", "").orEmpty()
        if (domain.isEmpty() || (password.isEmpty() && !viaSs())) return null
        val cfg = Relay.newServerConfig()
        cfg.domain = domain
        cfg.password = password
        cfg.mode = "single"
        cfg.edges = prefs.getString("tunnelEdges", "").orEmpty()
        cfg.pin = prefs.getString("tunnelPin", "").orEmpty()
        cfg.port = tunnelPort()
        applySs(cfg)
        return cfg
    }

    /** The Shadowsocks settings onto a config, when that is the way in. */
    private fun applySs(cfg: relay.ServerConfig): Boolean {
        if (!viaSs()) return false
        cfg.transport = "ss"
        cfg.ssMethod = prefs.getString("tunnelSsMethod", "").orEmpty()
        cfg.ssPassword = prefs.getString("tunnelSsPassword", "").orEmpty()
        cfg.ssPort = prefs.getInt("tunnelSsPort", 0).toLong()
        cfg.ssExitPort = prefs.getInt("tunnelSsExitPort", 0).toLong()
        return true
    }

    /**
     * Blank means unchanged, not cleared: the passwords are never shown back,
     * so treating empty as erase would wipe them whenever the domain changed.
     * A new domain drops the edges, which belong to the old one.
     */
    fun saveTunnel(domain: String, password: String, apiPassword: String) {
        val was = prefs.getString("tunnelDomain", "")
        prefs.edit().apply {
            putString("tunnelDomain", domain.trim())
            if (password.isNotEmpty()) putString("tunnelPassword", password)
            if (apiPassword.isNotEmpty()) putString("tunnelApiPassword", apiPassword)
            // A new server: its edges, its certificate and its Shadowsocks
            // were the old one's - and so were its shared locations, and
            // the links made for them.
            if (domain.trim() != was) {
                remove("tunnelEdges"); remove("tunnelPin"); remove("tunnelPort")
                remove("tunnelSsMethod"); remove("tunnelSsPassword")
                remove("tunnelSsPort"); remove("tunnelSsExitPort")
                putString("tunnelTransport", "ws")
                remove("tunnelExportId"); remove("tunnelExportSlots"); remove("exportLast")
            }
        }.apply()
        _tunnel.value = readTunnel()
        _export.update { readExport(it) }
    }

    /**
     * The two passwords, made here when there are none yet. The install
     * command carries them to the server, so the app already holds what the
     * server will ask for and nothing has to be copied back.
     */
    private fun ensurePasswords() {
        fun make(): String {
            val bytes = ByteArray(15).also { java.security.SecureRandom().nextBytes(it) }
            return Base64.encodeToString(bytes, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)
        }
        prefs.edit().apply {
            if (prefs.getString("tunnelPassword", "").isNullOrEmpty()) putString("tunnelPassword", make())
            if (prefs.getString("tunnelApiPassword", "").isNullOrEmpty()) putString("tunnelApiPassword", make())
        }.apply()
        _tunnel.value = readTunnel()
    }

    fun setWay(way: Way) {
        prefs.edit().putString("mode", way.key).apply()
        _way.value = way
    }

    /**
     * Takes the upstream relay away: the key's server, its passwords, its
     * certificate and its Shadowsocks, and the way back to the provider.
     * Refused while the relay is carrying the connection, because the tunnel
     * would lose its server underneath it.
     */
    fun forgetRelay(): Said {
        if (RelayVpnService.exitAddress.isNotEmpty() && _way.value != Way.PROVIDER) {
            return Said.no("Disconnect first: the relay is carrying the connection right now.")
        }
        prefs.edit().apply {
            listOf("tunnelDomain", "tunnelPassword", "tunnelApiPassword", "tunnelPin", "tunnelPort",
                "tunnelEdges", "tunnelSsMethod", "tunnelSsPassword", "tunnelSsPort", "tunnelSsExitPort",
                "tunnelTransport", "tunnelExportId", "tunnelExportSlots", "exportLast").forEach { remove(it) }
        }.apply()
        stopRelayed()
        setWay(Way.PROVIDER)
        _tunnel.value = readTunnel()
        _export.update { readExport(it) }
        return Said(true, "Removed.")
    }

    // -- messages: what the home screen said, kept behind the bell -----------------

    private val _notes = MutableStateFlow<List<Note>>(emptyList())
    /** Oldest first, the last sixty, as the desktop keeps them. */
    val notes: StateFlow<List<Note>> = _notes.asStateFlow()
    private val _notesSeen = MutableStateFlow(0)
    /** How many of [notes] had been seen when the bell was last opened. */
    val notesSeen: StateFlow<Int> = _notesSeen.asStateFlow()

    /** One more message, unless it is the one already at the end. */
    fun note(text: String, bad: Boolean) {
        val said = text.trim()
        if (said.isEmpty() || _notes.value.lastOrNull()?.text == said) return
        val all = _notes.value + Note(said, bad, System.currentTimeMillis())
        val drop = (all.size - 60).coerceAtLeast(0)
        _notes.value = all.drop(drop)
        _notesSeen.update { (it - drop).coerceAtLeast(0) }
    }

    fun notesRead() { _notesSeen.value = _notes.value.size }

    fun clearNotes() {
        _notes.value = emptyList()
        _notesSeen.value = 0
    }

    /** Read when the tunnel is built, so from the next connect. True if one is up now. */
    fun setWebrtcGuard(on: Boolean): Boolean {
        prefs.edit().putBoolean("webrtcGuard", on).apply()
        _webrtcGuard.value = on
        return RelayVpnService.exitAddress.isNotEmpty()
    }

    /** Applied at once when connected: the service is told to follow, or to stop. */
    fun setGeoSpoof(on: Boolean) {
        prefs.edit().putBoolean("geoSpoof", on).apply()
        _geoSpoof.value = on
        if (RelayVpnService.exitAddress.isEmpty()) return
        try {
            app.startService(Intent(app, RelayVpnService::class.java)
                .setAction(RelayVpnService.ACTION_SEEN)
                .putExtra(RelayVpnService.EXTRA_SEEN_COUNTRY, RelayVpnService.seenCountry))
        } catch (e: Exception) {
            Log.w(RelayVpnService.TAG, "geo: ${e.message}")
        }
    }

    /** Whether Relay is picked as the mock location app - geo spoof's one requirement. */
    fun mockLocationAllowed(): Boolean = com.erelay.relay.GeoMock.allowed(app)

    /** Takes effect on the next connect: routes are fixed when the tun is built. */
    fun setAllowLan(on: Boolean): Boolean {
        prefs.edit().putBoolean("allowLan", on).apply()
        _allowLan.value = on
        return RelayVpnService.exitAddress.isNotEmpty()
    }

    // -- sharing on the Wi-Fi ---------------------------------------------------------
    //
    // The service starts the share after the tunnel is up when the pref is on
    // (RelayVpnService.shareOnLan), and the core ends it with the tunnel. These
    // are for the switch pressed while connected, and for the screen's view of it.

    private fun tunnelUp() = RelayVpnService.exitAddress.isNotEmpty()

    /** Starts, restarts or stops the share to match the prefs, when a tunnel is up. */
    private fun applyLanShare(): Said {
        if (!tunnelUp()) return Said.OK
        RelayVpnService.stopLanShare()
        if (_lanShare.value) {
            try {
                RelayVpnService.startLanShare(_lanSharePort.value, _lanSharePassword.value)
            } catch (e: Exception) {
                Log.w(RelayVpnService.TAG, "sharing on the local network: ${e.message}")
                return Said(false, e.message ?: "Could not start sharing.")
            }
        }
        return Said.OK
    }

    /** On: starts at once when connected, else with the next connect. */
    suspend fun setLanShare(on: Boolean): Said = withContext(io) {
        prefs.edit().putBoolean("lanShare", on).apply()
        _lanShare.value = on
        val r = applyLanShare()
        readLanShare()
        r
    }

    /** A port from 1024 up: below that Android does not let an app listen. */
    suspend fun setLanSharePort(port: Int): Said {
        if (port !in 1024..65535) return Said(false, "Use a port between 1024 and 65535.")
        return withContext(io) {
            prefs.edit().putInt("lanSharePort", port).apply()
            _lanSharePort.value = port
            val r = if (_lanShare.value) applyLanShare() else Said.OK
            readLanShare()
            r
        }
    }

    suspend fun setLanSharePassword(password: String): Said = withContext(io) {
        val clean = password.trim()
        prefs.edit().putString("lanSharePassword", clean).apply()
        _lanSharePassword.value = clean
        val r = if (_lanShare.value) applyLanShare() else Said.OK
        readLanShare()
        r
    }

    /** Asks the core how the share stands. Cheap; called every few seconds while Settings shows it. */
    suspend fun refreshLanShare() = withContext(io) { readLanShare() }

    private fun readLanShare() {
        _lanState.value = try {
            val j = JSONObject(RelayVpnService.lanShareJSON())
            val a = j.optJSONArray("addrs")
            LanShareState(
                on = j.optBoolean("on"),
                port = j.optInt("port"),
                addrs = List(a?.length() ?: 0) { a!!.getString(it) },
                clients = j.optInt("clients"),
            )
        } catch (e: Exception) {
            LanShareState()
        }
    }

    // -- the split tunnel ----------------------------------------------------------
    //
    // Four prefs, read by the service when it builds the interface - which is
    // the only moment they can mean anything, since which apps an interface
    // admits is fixed when it is established. So, like the LAN switch, a
    // change takes effect on the next connect, and [splitPending] says so
    // while a tunnel built with the old one is still up.

    private fun prefLines(key: String): List<String> =
        prefs.getString(key, "").orEmpty().lines().map { it.trim() }.filter { it.isNotEmpty() }

    private fun readSplit() = SplitPlan(
        mode = SplitMode.of(prefs.getString("splitMode", "off")),
        iran = prefs.getBoolean("splitIran", true),
        apps = prefLines("splitApps").toSet(),
        domains = prefLines("splitDomains").distinct(),
    )

    /** Saved, and noted as waiting for a reconnect if a tunnel is up or on its way. */
    private fun changedSplit(next: SplitPlan) {
        _split.value = next
        val mode = _conn.value.mode
        if (mode == Mode.ON || mode == Mode.BUSY) _splitPending.value = true
    }

    fun setSplitMode(mode: SplitMode) {
        prefs.edit().putString("splitMode", mode.key).apply()
        changedSplit(_split.value.copy(mode = mode))
    }

    fun setSplitIran(on: Boolean) {
        prefs.edit().putBoolean("splitIran", on).apply()
        changedSplit(_split.value.copy(iran = on))
    }

    fun setSplitApp(pkg: String, on: Boolean) {
        val was = _split.value.apps
        val next = if (on) was + pkg else was - pkg
        if (next == was) return
        prefs.edit().putString("splitApps", next.joinToString("\n")).apply()
        changedSplit(_split.value.copy(apps = next))
    }

    /**
     * Add what was typed: a domain (which takes every name under it), an
     * address, or a range. Several at once when they are pasted together,
     * split on spaces and commas - and then all or none, so a typo is fixed
     * in the field rather than hunted for in the list. The core says what is
     * acceptable and how it is written down, the same check the desktop's
     * list goes through.
     */
    suspend fun addSplitDomain(text: String): Said = withContext(io) {
        val typed = text.split(Regex("[\\s,]+")).map { it.trim() }.filter { it.isNotEmpty() }
        if (typed.isEmpty()) return@withContext Said.no("Type a domain, an address or a range.")
        val got = mutableListOf<String>()
        for (t in typed) {
            val n = try {
                Relay.splitNormalize(t).trim()
            } catch (e: Exception) {
                ""
            }
            if (n.isEmpty()) {
                return@withContext Said.no("“$t” is not a domain, an IPv4 address or a range " +
                    "like 5.6.0.0/16.")
            }
            if (n !in got) got += n
        }
        val had = _split.value.domains
        val fresh = got.filter { it !in had }
        if (fresh.isEmpty()) {
            return@withContext Said(true,
                if (got.size == 1) "${got[0]} is already on the list." else "Those are already on the list.")
        }
        val next = had + fresh
        prefs.edit().putString("splitDomains", next.joinToString("\n")).apply()
        changedSplit(_split.value.copy(domains = next))
        Said(true, if (fresh.size == 1) "Added ${fresh[0]}." else "Added ${fresh.size}.")
    }

    fun removeSplitDomain(entry: String) {
        val next = _split.value.domains.filter { it != entry }
        prefs.edit().putString("splitDomains", next.joinToString("\n")).apply()
        changedSplit(_split.value.copy(domains = next))
    }

    /**
     * The core's list of Iranian apps, read once. Empty is not remembered as
     * the answer, so a core that could not say the first time is asked again.
     */
    private fun iranSet(): Set<String> {
        _iranApps.value.takeIf { it.isNotEmpty() }?.let { return it }
        val got = try {
            Relay.splitIranApps().lines().map { it.trim() }.filter { it.isNotEmpty() }.toSet()
        } catch (e: Exception) {
            emptySet<String>()
        }
        _iranApps.value = got
        return got
    }

    /**
     * The apps the split tunnel's picker offers: everything with an icon in
     * the launcher, which is what a person thinks of as their apps - not the
     * hundreds of services and providers behind them - sorted by name, and
     * never this one, which the tunnel already leaves out of itself.
     */
    suspend fun installedApps(): List<InstalledApp> = withContext(io) {
        val pm = app.packageManager
        val iran = iranSet()
        val launchable = try {
            pm.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
                .mapNotNull { it.activityInfo?.packageName }.toSet()
        } catch (e: Exception) {
            emptySet<String>()
        }
        val installed = try {
            pm.getInstalledApplications(0)
        } catch (e: Exception) {
            emptyList<ApplicationInfo>()
        }
        installed
            .filter { it.packageName != app.packageName && it.packageName in launchable }
            .map { info ->
                InstalledApp(
                    pkg = info.packageName,
                    label = pm.getApplicationLabel(info).toString().ifBlank { info.packageName },
                    iranian = info.packageName in iran,
                    system = (info.flags and ApplicationInfo.FLAG_SYSTEM) != 0,
                )
            }
            .sortedBy { it.label.lowercase() }
    }

    /** Look for a way in now: fifty-odd TLS handshakes, a few seconds. */
    suspend fun rescanEdges(): Said = withContext(io) {
        val domain = prefs.getString("tunnelDomain", "").orEmpty()
        if (domain.isEmpty()) return@withContext Said.no("No server domain saved yet.")
        val found = JSONObject(Relay.scanEdgesJSON(domain, tunnelPort(), 40000L))
        val edges = found.optJSONArray("edges").strings()
        if (edges.isNotEmpty()) {
            prefs.edit().putString("tunnelEdges", edges.joinToString("\n")).apply()
            _tunnel.value = readTunnel()
            Said(true, "${edges.size} ways in. Using ${edges[0]}.")
        } else {
            Said.no(found.optString("error").ifEmpty { "No way in answered." })
        }
    }

    /**
     * Carry something through the tunnel rather than checking a port. On a
     * failure, scan once for another way in and ask again through it - once,
     * because a Test that retries forever never finishes.
     */
    suspend fun testTunnel(): Said = withContext(io) {
        val domain = prefs.getString("tunnelDomain", "").orEmpty()
        val password = prefs.getString("tunnelPassword", "").orEmpty()
        if (domain.isEmpty() || password.isEmpty()) {
            return@withContext Said.no("Set the domain and password first.")
        }
        val mode = if (_way.value == Way.PROVIDER) "single" else _way.value.key
        val cfg = Relay.newServerConfig()
        cfg.domain = domain
        cfg.password = password
        cfg.mode = mode
        cfg.edges = prefs.getString("tunnelEdges", "").orEmpty()
        cfg.pin = prefs.getString("tunnelPin", "").orEmpty()
        cfg.port = tunnelPort()
        // Straight to the address: there is no other way in to go looking
        // for, so a failure is the answer rather than a reason to scan.
        if (applySs(cfg)) {
            return@withContext try {
                ask(cfg)
            } catch (e: Exception) {
                Said.no("$domain:${cfg.ssPort} did not carry anything over Shadowsocks: " +
                    (e.message ?: e.toString()).take(140))
            }
        }
        try {
            ask(cfg)
        } catch (first: Exception) {
            val scan = JSONObject(Relay.scanEdgesJSON(domain, tunnelPort(), 40000L))
            val found = scan.optJSONArray("edges").strings()
            if (found.isEmpty()) {
                return@withContext Said.no("No way in: " +
                    scan.optString("error").ifEmpty { first.message ?: first.toString() })
            }
            prefs.edit().putString("tunnelEdges", found.joinToString("\n")).apply()
            _tunnel.value = readTunnel()
            cfg.edges = found.joinToString("\n")
            try {
                ask(cfg)
            } catch (second: Exception) {
                Said.no("Found a way in at ${found[0]} and the tunnel still will not carry " +
                    "anything: " + (second.message ?: second.toString()).take(120))
            }
        }
    }

    private fun ask(cfg: relay.ServerConfig): Said {
        val seen = JSONObject(Relay.testServer(cfg, 20000L))
        // A server by address: its certificate, kept the first time it is
        // seen and required from then on.
        val pin = seen.optString("pin")
        if (pin.isNotEmpty() && cfg.pin.isEmpty()) {
            prefs.edit().putString("tunnelPin", pin).apply()
            _tunnel.value = readTunnel()
        }
        return Said(true, "Carrying traffic - it comes out at ${seen.optString("ip")}.")
    }

    /**
     * One line that puts the installer on the server and runs it, with the
     * passwords this app holds - made now if there are none - so that once it
     * has run there is nothing left to do here but Test. The script travels
     * inside the command, because nothing hosts it.
     *
     * The leading space keeps it out of the server's shell history (Ubuntu's
     * bash ignores lines that start with one), passwords and all. No provider
     * account goes in it: server + exit sends the picked location's own
     * credential each time it connects.
     */
    fun installCommand(host: String): String? {
        val blob = try {
            app.assets.open("install-server.sh").use {
                Base64.encodeToString(it.readBytes(), Base64.NO_WRAP)
            }
        } catch (e: Exception) {
            return null
        }
        val server = host.trim()
        if (server.isEmpty()) return null
        if (server != prefs.getString("tunnelDomain", "")) saveTunnel(server, "", "")
        ensurePasswords()
        val pw = prefs.getString("tunnelPassword", "").orEmpty()
        val api = prefs.getString("tunnelApiPassword", "").orEmpty()
        return " mkdir -p /opt/relay && echo '$blob' | base64 -d > /opt/relay/install-server.sh" +
            " && bash /opt/relay/install-server.sh $server --password '$pw' --api-password '$api'"
    }

    /** What is running on the server, and whether it answers. */
    fun statusCommand(): String =
        "systemctl --no-pager --lines=0 status gost sing-box nginx | grep -E '^. |Active:';" +
            " ss -lnt | grep -E ':443 |:838[89] |127.0.0.1:(1000[0-3]|18080) '"

    /** Takes the tunnel off the server again, leaving anything else there alone. */
    fun uninstallCommand(): String {
        val host = prefs.getString("tunnelDomain", "").orEmpty().ifEmpty { "SERVER" }
        return "systemctl disable --now gost sing-box;" +
            " rm -f /etc/systemd/system/gost.service /etc/systemd/system/sing-box.service" +
            " /usr/local/bin/gost /usr/local/bin/sing-box" +
            " /etc/nginx/sites-enabled/relay-$host.conf /etc/nginx/sites-available/relay-$host.conf;" +
            " rm -rf /etc/gost /etc/sing-box /etc/relay /opt/relay;" +
            " systemctl daemon-reload; systemctl reload nginx"
    }

    // -- configs for other devices ----------------------------------------------
    //
    // Settings → Share with other devices. The server keeps numbered slots for
    // devices that have no Relay of their own: slot 0 leaves from the server
    // itself, slots 1 to n from a provider exit this app chooses. A run finds,
    // for each location on the list, the exit there that uploads best from the
    // server - the very search server + exit makes before it connects - and
    // pins the next slot to it; then the core writes the links. Nothing here
    // builds a tunnel: the server's API is asked, and an upload is carried
    // through the server to time each exit, all from the app's own process.
    //
    // The socket protector is left as it is, which is how testTunnel leaves
    // it. While a tunnel is up it is the live service's protect(), and that
    // keeps these sockets out of the tunnel exactly as it keeps the service's
    // own. When the service stops it hands the hook back - stopTunnel() sets
    // it to null - so the core's dialControl never points at a service that
    // can no longer answer, and a dial from here is a plain dial.

    private fun readExport(was: ExportRun): ExportRun = was.copy(
        ready = !prefs.getString("tunnelDomain", "").isNullOrEmpty() &&
            !prefs.getString("tunnelPassword", "").isNullOrEmpty() &&
            !prefs.getString("tunnelExportId", "").isNullOrEmpty(),
        slots = prefs.getInt("tunnelExportSlots", 0),
        last = prefs.getString("exportLast", null)?.let { parseExportResult(it) },
    )

    /**
     * Put a location on the share list, or take it off. False when it would
     * not fit: the server keeps a fixed number, and the list is the order the
     * slots are given out in, so nothing is dropped off the end to make room.
     */
    fun setExportPick(code: String, on: Boolean): Boolean {
        val was = _exportPicks.value
        val next = when {
            on && code in was -> return true
            on && was.size >= _export.value.slots -> return false
            on -> was + code
            else -> was - code
        }
        prefs.edit().putString("exportPicks", next.joinToString("\n")).apply()
        _exportPicks.value = next
        return true
    }

    /**
     * Every location on the phone, for the share chooser. The exit list's own
     * when it shows everything; read afresh when it shows Starred, because a
     * location shared is looked for among every exit the phone has - the run
     * loads the whole folder, as server + exit does - and a chooser narrowed
     * to the starred few would hide most of what can be picked.
     */
    suspend fun shareCountries(): List<Country> = withContext(io) {
        shareList?.let { return@withContext it }
        val got = if (_source.value == "all" && _countries.value.isNotEmpty()) {
            _countries.value
        } else {
            try {
                val c = Relay.newClient("", "")
                c.load()
                parseCountries(c.countriesJSON())
            } catch (e: Exception) {
                emptyList()
            }
        }
        if (got.isNotEmpty()) shareList = got
        got
    }

    private val exportBusy = AtomicBoolean(false)
    @Volatile private var exportStop = false

    /**
     * Start a run in the core's own scope rather than the screen's: one
     * location takes the better part of a minute, and a run over eight
     * should not end because somebody closed Settings to wait. The screen
     * reads [export] whenever it comes back.
     */
    fun startExport(picks: List<ExportPick>): Said {
        if (_export.value.running || exportBusy.get()) return Said.no("Already making configs.")
        scope.launch { runExport(picks) }
        return Said.OK
    }

    /** Stop after the location being tested: the core's search cannot be cut off half way. */
    fun stopExport() {
        if (!_export.value.running) return
        exportStop = true
        _export.update { it.copy(stopping = true) }
    }

    /**
     * Pin a slot to each of [picks], in order, and make every slot's links.
     *
     * The server's own exit-chain is read first and put back last, whatever
     * happens between: the search that finds a location's best exit leaves
     * that chain on the winner, and the user's own server + exit connection
     * leaves by it. Then the server is asked to write it all to its file, so
     * the slots outlive a reboot.
     *
     * A location that fails says why on its own row and the rest carry on. A
     * server that refuses - its API password, or no answer at all - stops the
     * run, because no other location would fare better; the slots pinned
     * before that still get their links.
     */
    suspend fun runExport(picks: List<ExportPick>): Said = withContext(io) {
        if (!exportBusy.compareAndSet(false, true)) return@withContext Said.no("Already making configs.")
        try {
            exportStop = false
            val said = try {
                exportNow(picks)
            } catch (e: Exception) {
                Said.no(e.message ?: e.toString())
            }
            if (!said.ok) _export.update { it.copy(error = said.text) }
            said
        } finally {
            _export.update { it.copy(running = false, stopping = false, phase = "") }
            exportBusy.set(false)
        }
    }

    private fun exportNow(picks: List<ExportPick>): Said {
        val domain = prefs.getString("tunnelDomain", "").orEmpty()
        val password = prefs.getString("tunnelPassword", "").orEmpty()
        val api = prefs.getString("tunnelApiPassword", "").orEmpty()
        val id = prefs.getString("tunnelExportId", "").orEmpty()
        val slots = prefs.getInt("tunnelExportSlots", 0)
        when {
            domain.isEmpty() || password.isEmpty() ->
                return Said.no("Set up your own server under Settings → Connection first.")
            id.isEmpty() || slots < 1 ->
                return Said.no("Your server's key keeps no locations for other devices. Run the " +
                    "installer from this version on the server again and paste the new key it prints.")
            api.isEmpty() ->
                return Said.no("This server's API password is missing. Paste its key again under " +
                    "Settings → Connection.")
            picks.size > slots ->
                return Said.no("Your server keeps $slots locations. Take ${picks.size - slots} off the list.")
            // A connect through server + exit is setting the very chain this
            // borrows; the two would fight over it.
            _conn.value.mode == Mode.BUSY ->
                return Said.no("Wait for the connection to finish, then try again.")
        }
        // The same accounts server + exit connects with: each exit is set on
        // the server with its own provider's credential, and the slot keeps it.
        val surfshark = credentials(Accounts.SURFSHARK)
        val windscribe = credentials(Accounts.WINDSCRIBE)
        if (picks.isNotEmpty() && surfshark == null && windscribe == null) {
            return Said.no("No provider account to find exits with. Add one under Settings → Accounts.")
        }

        _export.update {
            it.copy(running = true, stopping = false, phase = "starting", index = 0, error = "",
                steps = picks.mapIndexed { i, p -> ExportStep(k = i + 1, code = p.code, name = p.name) })
        }

        // Built as the service builds it for server + exit: the upload that
        // times each exit is carried the way that connection carries it.
        val cfg = Relay.newServerConfig()
        cfg.domain = domain
        cfg.password = password
        cfg.mode = "multi"
        cfg.edges = prefs.getString("tunnelEdges", "").orEmpty()
        cfg.pin = prefs.getString("tunnelPin", "").orEmpty()
        cfg.port = tunnelPort()
        val viaSs = applySs(cfg)
        if (!viaSs && cfg.edges.isBlank() && picks.isNotEmpty()) {
            cfg.edges = try {
                Relay.scanEdges(domain, tunnelPort(), 30000L)
            } catch (e: Exception) {
                ""
            }
            if (cfg.edges.isBlank()) {
                return Said.no("No way in to $domain answered. Press Test under Settings → Connection, " +
                    "then try again.")
            }
            prefs.edit().putString("tunnelEdges", cfg.edges).apply()
            _tunnel.value = readTunnel()
        }

        val notes = mutableListOf<String>()
        var fatal: String? = null
        if (picks.isNotEmpty()) {
            val c = Relay.newClient(surfshark?.first.orEmpty(), surfshark?.second.orEmpty())
            windscribe?.let { (user, pass) -> c.setCredentials(Accounts.WINDSCRIBE, user, pass) }
            try {
                c.load()
            } catch (e: Exception) {
                return Said.no("There are no servers on this phone to find exits in. Get them under " +
                    "Settings → Accounts.")
            }
            // A server that has never had server + exit set may have no
            // exit-chain to keep; then there is nothing to put back either.
            val saved: String? = try {
                Relay.saveServerChain(cfg, api, EXIT_CHAIN, EXPORT_API_MS)
            } catch (e: Exception) {
                val why = e.message ?: e.toString()
                if (!why.contains("no chain called")) return Said.no("$domain did not answer: ${why.take(160)}")
                null
            }
            try {
                for ((i, p) in picks.withIndex()) {
                    if (exportStop || fatal != null) {
                        setStep(i) { it.copy(phase = "skipped") }
                        continue
                    }
                    _export.update { it.copy(phase = "locations", index = i) }
                    setStep(i) { it.copy(phase = "testing") }
                    try {
                        val r = c.exportSlot(cfg, api, (i + 1).toLong(), p.code,
                            surfshark?.first.orEmpty(), surfshark?.second.orEmpty(),
                            windscribe?.first.orEmpty(), windscribe?.second.orEmpty(), 6L, 4000L)
                        setStep(i) {
                            it.copy(phase = "pinned", exit = r.name, provider = r.provider, upKBs = r.tookMs.toInt())
                        }
                    } catch (e: Exception) {
                        val why = e.message ?: e.toString()
                        if (serverRefused(why)) fatal = why
                        setStep(i) { it.copy(phase = "failed", error = placeFailed(why)) }
                    }
                }
            } finally {
                if (saved != null) {
                    _export.update { it.copy(phase = "restoring") }
                    try {
                        Relay.restoreServerChain(cfg, api, EXIT_CHAIN, saved, EXPORT_API_MS)
                    } catch (e: Exception) {
                        notes += "Your own server + exit could not be put back where it was (" +
                            (e.message ?: e.toString()).take(120) + "). The next connect through " +
                            "server + exit sets it again."
                    }
                }
            }
        }

        val steps = _export.value.steps
        val pinned = steps.filter { it.phase == "pinned" }
        if (pinned.isNotEmpty()) {
            _export.update { it.copy(phase = "saving") }
            try {
                Relay.persistServer(cfg, api, EXPORT_API_MS)
            } catch (e: Exception) {
                notes += "The server took the locations but could not save them (" +
                    (e.message ?: e.toString()).take(120) + "). They work until it restarts; make " +
                    "the configs again after that."
            }
        }

        _export.update { it.copy(phase = "links") }
        val asked = JSONArray().put(JSONObject().put("k", 0).put("name", SERVER_SLOT))
        for (s in pinned) asked.put(JSONObject().put("k", s.k).put("name", slotName(s.name)))
        val made = try {
            JSONArray(Relay.exportLinksJSON(domain, tunnelPort(), edgeList().firstOrNull().orEmpty(), id,
                asked.toString(), ssJson()))
        } catch (e: Exception) {
            return Said.no(e.message ?: "The links could not be made.")
        }
        val byK = made.objects().associateBy { it.optInt("k") }
        val own = byK[0]
        val rows = mutableListOf(ExportSlotLinks(
            k = 0, name = SERVER_SLOT, place = "", code = "", exit = domain,
            vless = own?.optString("vless").orEmpty(), vmess = own?.optString("vmess").orEmpty(),
            ss = own?.optString("ss").orEmpty(),
            error = if (own == null) "No link came back for the server." else "",
        ))
        // A run stopped part way leaves the slots after it as the last run
        // pinned them. Where that was the same place in the same slot, its
        // link still opens it, so it stays on screen rather than vanishing
        // because this run never got to it.
        val before = _export.value.last?.slots.orEmpty().associateBy { it.k }
        for (s in steps) {
            if (s.phase != "pinned" && s.phase != "failed") {
                before[s.k]?.takeIf { it.ok && it.code == s.code }?.let { rows += it }
                continue
            }
            val l = byK[s.k]
            rows += ExportSlotLinks(
                k = s.k, name = slotName(s.name), place = s.name, code = s.code,
                exit = s.exit, provider = s.provider, upKBs = s.upKBs,
                error = when {
                    s.phase == "failed" -> s.error
                    l == null -> "No link came back for this one."
                    else -> ""
                },
                vless = l?.optString("vless").orEmpty(), vmess = l?.optString("vmess").orEmpty(),
            )
        }
        val result = ExportResult(System.currentTimeMillis(), domain, rows, notes)
        prefs.edit().putString("exportLast", result.toJson()).apply()
        _export.update { it.copy(last = result) }
        fatal?.let { return Said.no("$domain stopped taking locations: ${it.take(160)}") }
        return Said(true, "Made ${rows.count { it.ok }} configs.")
    }

    private fun setStep(i: Int, change: (ExportStep) -> ExportStep) {
        _export.update { r -> r.copy(steps = r.steps.mapIndexed { j, s -> if (j == i) change(s) else s }) }
    }

    /**
     * Whether a slot failed at the server rather than at the location. The
     * core says it in words, not types: the API's own refusals begin "the
     * server", and a request that never reached it names the /api/ address
     * it was sent to.
     */
    private fun serverRefused(why: String) = why.startsWith("the server ") || "/api/" in why

    /** The core's word for why a location could not be pinned, said for a person. */
    private fun placeFailed(why: String): String = when {
        why.startsWith("no exit in") ->
            "This phone has no exits there any more. Pick it again from the list, or another."
        why.startsWith("no account for any exit in") ->
            "No account for the provider whose exits these are. Add one under Settings → Accounts."
        else -> why.take(160)
    }

    /** The key's Shadowsocks, for the server's own slot - or nothing, when the key had none. */
    private fun ssJson(): String = if (!hasSs()) "" else JSONObject()
        .put("method", prefs.getString("tunnelSsMethod", "").orEmpty())
        .put("password", prefs.getString("tunnelSsPassword", "").orEmpty())
        .put("port", prefs.getInt("tunnelSsPort", 0))
        .put("exitPort", prefs.getInt("tunnelSsExitPort", 0))
        .toString()

    private fun slotName(place: String) = "Relay · $place"

    /** A link as a QR code, for another phone's camera. Null when the core could not draw it. */
    suspend fun qrBitmap(text: String, px: Int): Bitmap? = withContext(io) {
        try {
            val png = Relay.qrpng(text, px.toLong())
            BitmapFactory.decodeByteArray(png, 0, png.size)
        } catch (e: Exception) {
            null
        }
    }

    /**
     * Onto the clipboard. A [sensitive] one - a link that opens the server -
     * is marked so, and Android 13 and later then shows dots in its preview
     * instead of the link, and keeps it out of the keyboard's suggestions.
     */
    fun copy(text: String, sensitive: Boolean = false) {
        val clip = ClipData.newPlainText("Relay", text)
        if (sensitive) {
            // ClipDescription.EXTRA_IS_SENSITIVE, by its value: the constant
            // is Android 13's, and older ones ignore the extra.
            clip.description.setExtras(PersistableBundle().apply {
                putBoolean("android.content.extra.IS_SENSITIVE", true)
            })
        }
        app.getSystemService(ClipboardManager::class.java)?.setPrimaryClip(clip)
    }

    /**
     * A newer release than this copy, once GitHub has said so: the home
     * screen's Update button shows only while this is not null.
     * [phase] is "" until pressed, then "downloading" or "installing".
     */
    data class UpdateState(val latest: String, val apk: String, val url: String,
                           val phase: String = "", val percent: Int = -1, val error: String = "")

    private val _update = MutableStateFlow<UpdateState?>(null)
    val update: StateFlow<UpdateState?> = _update.asStateFlow()

    /** Asked a little after start, then every six hours. */
    private suspend fun watchUpdates() {
        delay(20_000)
        while (true) {
            heardOf(Updates.check(appVersion))
            delay(6 * 3600_000L)
        }
    }

    /** What a check said - the background one or the About screen's button. */
    fun heardOf(a: Updates.Answer) {
        if (!a.ok) return
        val now = _update.value
        _update.value = when {
            !a.newer -> null
            now != null && now.latest == a.latest -> now
            else -> UpdateState(a.latest, a.apk, a.url)
        }
    }

    /** The Update button: download the APK and hand it to Android's installer. */
    fun installUpdate() {
        val u = _update.value ?: return
        if (u.phase == "downloading") return
        if (u.apk.isEmpty()) {
            app.startActivity(Intent(Intent.ACTION_VIEW, android.net.Uri.parse(u.url))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            return
        }
        _update.value = u.copy(phase = "downloading", percent = -1, error = "")
        scope.launch {
            try {
                var shown = -1
                val apk = UpdateInstall.download(app, u.apk) { done, total ->
                    val p = if (total > 0) (100 * done / total).toInt() else -1
                    if (p != shown) {
                        shown = p
                        _update.value = _update.value?.copy(percent = p)
                    }
                }
                _update.value = _update.value?.copy(phase = "installing", percent = 100)
                withContext(Dispatchers.Main) { UpdateInstall.install(app, apk) }
                // The installer is Android's now; if it is dismissed, the
                // button is there to press again.
                delay(3000)
                _update.value = _update.value?.copy(phase = "")
            } catch (e: Exception) {
                _update.value = _update.value?.copy(phase = "",
                    error = e.message ?: "The download failed.")
            }
        }
    }

    /**
     * What changed since the last version shown (WhatsNew), for the window
     * opened once after an update. [fresh] is a first run, which has nothing
     * to catch up on: it only records the version. Recorded as seen as it is
     * handed out, so however the window goes away it does not come back.
     */
    fun whatsNew(fresh: Boolean): List<WhatsNew.Entry> {
        val current = appVersion
        if (current.isEmpty()) return emptyList()
        val seen = prefs.getString("seenVersion", null)
        val found = if (fresh) emptyList() else try {
            val text = app.assets.open(WhatsNew.ASSET).bufferedReader().use { it.readText() }
            WhatsNew.pick(WhatsNew.parse(text), seen, current)
        } catch (e: Exception) {
            emptyList()
        }
        if (seen != current) prefs.edit().putString("seenVersion", current).apply()
        return found
    }

    val dataFolder: String get() = AppFiles.root(app).absolutePath
    val version: String get() = try { Relay.version() } catch (e: Throwable) { "" }
    val appVersion: String get() = try {
        app.packageManager.getPackageInfo(app.packageName, 0).versionName.orEmpty()
    } catch (e: Exception) {
        ""
    }

    @Suppress("unused")
    private fun JSONArray.toList(): List<String> = (0 until length()).map { optString(it) }
}

/** The pool code for one exit per country. */
const val QUICK = "quick"

/**
 * The server's own way out to a provider, which server + exit points and a
 * share run borrows - each location's search leaves it on that location's
 * winner - and puts back.
 */
private const val EXIT_CHAIN = "exit-chain"

/** Why an export cannot go through the relay: the desktop's words. */
const val NO_SS = "Your relay's key has no Shadowsocks, and a phone can reach a relay only over it. " +
    "Set it up on the server and save the new key."

/** One request to the server's API: what the core gives its own SetExit. */
private const val EXPORT_API_MS = 15_000L

/** What another device lists the server's own slot as. */
const val SERVER_SLOT = "Relay · server"
