package com.erelay.relay

import android.content.Context
import org.json.JSONObject
import relay.Relay

/**
 * Signing in and fetching what a provider publishes.
 *
 * The window has always had these buttons. On a phone they answered "not
 * built yet", which meant the only way to get exits onto one was to pin them
 * on a desktop and push the files across.
 *
 * The HTTP is all in the Go core, because the three ways of reaching an API
 * from a filtered line live there - through whatever is carrying traffic,
 * straight at it, or at an address found over DNS-over-HTTPS with the name
 * still on the handshake. What is here is the part that belongs to the phone:
 * which folder the answer lands in, and which account it belongs to.
 */
object Providers {

    // Firefox Accounts will not take Go's HTTPS; the core asks the phone's.
    init { Relay.setFirefoxHTTPS(PlatformHttps) }

    /** Long enough for a fetch that may go around a filter twice. */
    private const val PATIENCE = 45000L

    /**
     * Surfshark publishes its fleet to anybody, so this is a fetch and some
     * writes. The configs land unpinned in their own inbox, where a pin run
     * will find them.
     */
    fun surfshark(): JSONObject = JSONObject(Relay.surfsharkServersJSON(PATIENCE))

    /**
     * Windscribe's list is public too - it is the sign-in that is not. The
     * inbox is a different folder, because the two providers' unpinned
     * configs have to be countable apart for the cards to say what is waiting.
     */
    fun windscribe(freeOnly: Boolean): JSONObject =
        JSONObject(Relay.windscribeServersJSON(freeOnly, PATIENCE))

    /** Half one of a Windscribe sign-in: a token, and the puzzle with it. */
    fun begin(username: String, password: String): JSONObject =
        JSONObject(Relay.windscribeBeginJSON(username, password, PATIENCE))

    /**
     * Half two, and the only attempt there is.
     *
     * A token is spent whether or not the answer was right, so a retry with
     * the same one is how an account gets rate-limited for a mistake it has
     * already made. The page knows this and closes its dialog either way.
     */
    fun finish(
        username: String, password: String, token: String, solution: String,
        trailX: String, trailY: String, code2fa: String,
    ): JSONObject = JSONObject(Relay.windscribeFinishJSON(
        username, password, token, solution, trailX, trailY, code2fa, PATIENCE))

    /** A session turned into the credential the proxy takes. */
    fun credentials(session: String): JSONObject =
        JSONObject(Relay.windscribeCredentialsJSON(session, PATIENCE))

    /**
     * Sign in, and keep what came of it.
     *
     * One place rather than two, because the three things a successful login
     * produces - a session, a proxy credential, and a roster entry - are only
     * ever useful together. A login that stored the session and failed to
     * fetch the credential would be an account that looks signed in and
     * cannot connect.
     */
    fun signIn(
        ctx: Context, username: String, password: String, label: String,
        token: String, solution: String, trailX: String, trailY: String,
        code2fa: String,
    ): JSONObject {
        val session = finish(username, password, token, solution, trailX, trailY, code2fa)
        if (!session.optBoolean("ok")) return session

        val hash = session.optString("session")
        val creds = credentials(hash)
        if (!creds.optBoolean("ok")) return creds

        val plan = session.optJSONObject("plan")
        Accounts.put(
            ctx, Accounts.WINDSCRIBE, label, session.optString("username", username),
            password = password, session = hash,
            proxyUser = creds.optString("user"), proxyPass = creds.optString("password"),
            plan = plan,
        )

        return JSONObject().apply {
            put("ok", true)
            put("username", session.optString("username", username))
            put("credentials", true)
            put("remembered", true)
            put("error", "")
            put("premium", session.optBoolean("premium"))
            put("usage", plan?.optString("usage").orEmpty())
            put("limit", Accounts.liveLimit(plan))
        }
    }

    /** What a session's account is allowed right now, as the core words it. */
    fun status(session: String): JSONObject =
        JSONObject(Relay.windscribeStatusJSON(session, PATIENCE))

    /**
     * Ask Windscribe about the account in use and keep the answer: its
     * plan, or null when there is no session or the API did not answer -
     * which on a filtered line it may not, so the kept one is the fallback.
     */
    fun checkPlan(ctx: Context): JSONObject? {
        val account = Accounts.active(ctx, Accounts.WINDSCRIBE) ?: return null
        val id = account.optString("id")
        val hash = Secrets.get(ctx, "session:$id")
        if (hash.isNullOrEmpty()) return null
        val got = try { status(hash) } catch (e: Exception) { return null }
        val plan = if (got.optBoolean("ok")) got.optJSONObject("plan") else null
        if (plan != null) Accounts.setPlan(ctx, id, plan)
        return plan
    }

    /**
     * A fresh proxy credential from the session already held.
     *
     * The one call the app makes on its own, forever after the one login -
     * which is what makes the session worth keeping rather than the password.
     */
    fun refresh(ctx: Context): JSONObject {
        val account = Accounts.active(ctx, Accounts.WINDSCRIBE)
            ?: return JSONObject().put("ok", false)
                .put("error", "No Windscribe account is signed in.")
        val hash = Secrets.get(ctx, "session:" + account.optString("id"))
        if (hash.isNullOrEmpty()) {
            return JSONObject().put("ok", false).put("error",
                "That account was adopted from a credential file, so there is " +
                    "no session to refresh. Sign in again to get one.")
        }

        val creds = credentials(hash)
        if (!creds.optBoolean("ok")) return creds

        Accounts.put(
            ctx, Accounts.WINDSCRIBE, account.optString("label"),
            account.optString("username"), session = hash,
            proxyUser = creds.optString("user"), proxyPass = creds.optString("password"),
        )
        // A credential that refreshes is not an account that can connect: a
        // used-up free month refreshes perfectly and is refused everywhere.
        val plan = checkPlan(ctx)
        return JSONObject().put("ok", true).put("proxyUser", creds.optString("user"))
            .put("usage", plan?.optString("usage").orEmpty())
            .put("limit", Accounts.liveLimit(plan))
            .put("refetch", plan != null &&
                (if (Accounts.isFree(plan)) "free" else "pro") != Relay.windscribeFleetTier())
    }

    // -- NordVPN ----------------------------------------------------------------

    /**
     * NordVPN's fleet for an ordinary account. Unlike the other two, its list
     * carries each server's own address, so the configs are written already
     * pinned, straight into the folder the app reads - there is no inbox and
     * no pin step after.
     */
    fun nordvpn(perCity: Int): JSONObject =
        JSONObject(Relay.nordServersJSON(PATIENCE, perCity.toLong()))

    /**
     * Start a NordVPN sign-in: the page to open in the window, and the attempt
     * + verifier finishing it needs. NordVPN takes no email and password from
     * anything but its own pages, so the person signs in there and the window
     * comes back with a token - not a password this app ever sees.
     */
    fun nordBegin(): JSONObject = JSONObject(Relay.nordBeginJSON(PATIENCE))

    /**
     * The exchange token out of wherever the sign-in window ended - its
     * address, the Continue button's nordvpn:// link, or the token alone.
     * Empty when there is none yet, so the window is not done.
     */
    fun nordExchange(text: String): String = Relay.nordExchangeFrom(text)

    /**
     * Finish a NordVPN sign-in and keep what came of it: the exchange token
     * becomes the service credential the proxy takes, stored in the same
     * proxyUser/proxyPass slot Windscribe's uses. The token is spent and
     * signed out inside the core, so nothing is left as a login on the account.
     */
    fun nordComplete(
        ctx: Context, attempt: String, verifier: String, exchangeToken: String,
    ): JSONObject {
        val cred = JSONObject(Relay.nordCompleteJSON(attempt, verifier, exchangeToken, PATIENCE))
        if (!cred.optBoolean("ok")) return cred

        val username = cred.optString("username").ifEmpty { cred.optString("email") }
        Accounts.put(
            ctx, Accounts.NORDVPN, username, username,
            proxyUser = cred.optString("user"), proxyPass = cred.optString("password"),
        )
        return JSONObject().apply {
            put("ok", true)
            put("username", username)
            put("credentials", true)
            put("error", "")
        }
    }

    // -- Firefox VPN ------------------------------------------------------------

    /**
     * Mozilla's fleet. The names are Fastly's own and carry one address each,
     * so the configs are written already pinned, straight into the folder the
     * app reads - no inbox, no pin step.
     */
    fun firefox(): JSONObject = JSONObject(Relay.firefoxServersJSON(PATIENCE))

    /**
     * The account out of what Mozilla's sign-in page keeps in its own storage
     * (a JSON string, or the page's raw text). `ok` is false until the page
     * has one.
     */
    fun firefoxSessionFrom(storage: String): JSONObject =
        JSONObject(Relay.firefoxSessionFromJSON(storage))

    /**
     * Finish a Firefox sign-in and keep what came of it: the session token the
     * page left becomes a refresh token for the VPN and is then spent, so
     * nothing is left as a login on the Mozilla account. Then the first pass
     * is bought, which is also how a refusal is found now rather than at the
     * first connect.
     */
    fun firefoxComplete(ctx: Context, session: String, email: String): JSONObject {
        val got = JSONObject(Relay.firefoxCompleteJSON(session, PATIENCE))
        if (!got.optBoolean("ok")) return got

        val label = email.ifEmpty { "Firefox account" }
        val account = Accounts.put(
            ctx, Accounts.FIREFOX, label, label, session = got.optString("refresh"))
        val id = account.optString("id")
        Secrets.put(ctx, "fxAccess:$id", got.optString("access"))
        Secrets.put(ctx, "fxAccessExp:$id", got.optLong("accessExp").toString())

        val pass = firefoxPass(ctx, force = true)
        if (!pass.optBoolean("ok")) {
            // A sign-in that cannot buy a pass is an account that looks signed
            // in and cannot connect: it is not kept.
            Accounts.remove(ctx, id)
            return pass
        }
        return JSONObject().put("ok", true).put("username", label).put("error", "")
    }

    /**
     * A pass good for a while longer, for the account in use; bought when the
     * last one is within its margin of ending (or [force]). Hands it to the
     * core so every Firefox exit - the one a tunnel is already carrying
     * through included - sends the newest. Blocks: call off the main thread.
     */
    @Synchronized
    fun firefoxPass(ctx: Context, force: Boolean = false): JSONObject {
        val account = Accounts.active(ctx, Accounts.FIREFOX)
            ?: return JSONObject().put("ok", false)
                .put("error", "No Firefox VPN account is signed in.")
        val id = account.optString("id")
        val refresh = Secrets.get(ctx, "session:$id")
        if (refresh.isNullOrEmpty()) {
            return JSONObject().put("ok", false)
                .put("error", "Sign in to Firefox VPN again.")
        }
        val now = System.currentTimeMillis() / 1000
        val margin = Relay.firefoxPassMarginSeconds()
        val have = AppFiles.firefoxAuth(ctx).takeIf { it.isFile }?.readLines()
            ?.map { it.trim() }?.filter { it.isNotEmpty() }
        val exp = Secrets.get(ctx, "fxPassExp:$id")?.toLongOrNull() ?: 0L
        if (!force && have != null && have.size >= 2 && exp - now > margin) {
            Relay.setFirefoxPass(have[1])
            return JSONObject().put("ok", true).put("exp", exp).put("pass", have[1])
        }

        val got = JSONObject(Relay.firefoxPassJSON(
            refresh, Secrets.get(ctx, "fxAccess:$id").orEmpty(),
            Secrets.get(ctx, "fxAccessExp:$id")?.toLongOrNull() ?: 0L, PATIENCE))
        if (!got.optBoolean("ok")) return got

        // Whatever the account now holds, kept; the pass in the slot every
        // other provider's credential is read from.
        Secrets.put(ctx, "session:$id", got.optString("refresh"))
        Secrets.put(ctx, "fxAccess:$id", got.optString("access"))
        Secrets.put(ctx, "fxAccessExp:$id", got.optLong("accessExp").toString())
        Secrets.put(ctx, "fxPassExp:$id", got.optLong("exp").toString())
        Secrets.put(ctx, "proxyUser:$id", "bearer")
        Secrets.put(ctx, "proxyPass:$id", got.optString("pass"))
        Accounts.writeActive(ctx, Accounts.FIREFOX)
        Relay.setFirefoxPass(got.optString("pass"))
        return got
    }

    /**
     * The trail the puzzle piece was dragged along, as the core wants it.
     *
     * gomobile carries no arrays, so it crosses as text. The values arrive
     * from JavaScript as doubles even when they are whole numbers.
     */
    fun trail(values: List<*>?): String =
        (values ?: emptyList<Any?>())
            .mapNotNull { (it as? Number)?.toInt() }
            .joinToString(",")
}
