package com.erelay.relay.ui

import android.annotation.SuppressLint
import android.webkit.CookieManager
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebStorage
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.erelay.relay.data.Said
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import org.json.JSONObject
import org.json.JSONTokener
import kotlin.coroutines.resume

/** Mozilla's sign-in page, the one the desktop opens too. */
private const val SIGN_IN = "https://accounts.firefox.com/signin"

/**
 * What the window asks the page once a second: the account Mozilla's page
 * keeps in its own storage, whole, or null. By the name the page gives it,
 * with a look through the rest for the same thing under a name that has
 * changed. Nothing is typed into the page and nothing else is read.
 */
private const val READ = """(function(){
  var v = localStorage.getItem('__fxa_storage.accounts');
  if (v && v.indexOf('sessionToken') >= 0) return v;
  for (var i = 0; i < localStorage.length; i++) {
    var w = localStorage.getItem(localStorage.key(i)) || '';
    if (w.indexOf('"sessionToken"') >= 0) return w;
  }
  return null;
})()"""

/**
 * Firefox VPN's sign-in, in a window of our own.
 *
 * Mozilla takes an email and password only from its own page - a login that
 * does not come from a browser is answered by an empty 406 - so the person
 * signs in on that page here, a WebView, and the email, password, captcha and
 * any emailed code all go into it and no further. Unlike NordVPN's, the page
 * does not finish on an address that carries a token: it keeps the account it
 * signed in to in its own storage, so the window reads that, once a second,
 * and closes itself when there is a confirmed account in it. The session
 * token in there is traded for a refresh token for the VPN and spent (see
 * core/firefox.go); what is kept is that refresh token, never the password.
 *
 * While it is open the page goes out through the connection that is up, if
 * one is (see PageProxy) - the line that cannot reach Mozilla is the reason
 * someone is running Relay to sign in at all.
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun FirefoxLoginWindow(
    open: Boolean,
    lend: suspend () -> Boolean,
    giveBack: () -> Unit,
    session: (String) -> JSONObject,
    finish: suspend (String, String) -> Said,
    onClose: () -> Unit,
    onDone: (String) -> Unit,
) {
    if (!open) return

    var error by remember { mutableStateOf<String?>(null) }
    // "starting" taking the line, "page" the window is up, "finishing" trading
    // the session, "done" closing on success.
    var phase by remember { mutableStateOf("starting") }
    var loading by remember { mutableStateOf(true) }
    var webView by remember { mutableStateOf<WebView?>(null) }
    var lent by remember { mutableStateOf(false) }
    var heard by remember { mutableStateOf("") }
    val scope = rememberCoroutineScope()

    DisposableEffect(Unit) { onDispose { giveBack() } }

    LaunchedEffect(Unit) {
        phase = "starting"; loading = true; error = null
        // Before the page exists: a WebView that has started loading on the
        // bare line has already lost.
        lent = lend()
        // An account left in the page's storage by the last window would be
        // taken for this one.
        WebStorage.getInstance().deleteAllData()
        CookieManager.getInstance().removeAllCookies(null)
        phase = "page"
    }

    // The watch: ask the page what it has stored, until it holds an account
    // Mozilla has confirmed - or has already moved on to its settings, which
    // is what it does once the emailed code is in.
    LaunchedEffect(phase) {
        if (phase != "page") return@LaunchedEffect
        delay(3000)
        while (phase == "page") {
            val wv = webView
            if (wv != null) {
                val raw = suspendCancellableCoroutine<String?> { k ->
                    try { wv.evaluateJavascript(READ) { k.resume(it) } } catch (e: Exception) { k.resume(null) }
                }
                val text = raw?.let {
                    try { JSONTokener(it).nextValue() as? String } catch (e: Exception) { null }
                }
                if (!text.isNullOrEmpty()) {
                    val got = session(text)
                    val settled = got.optBoolean("verified") || wv.url.orEmpty().contains("/settings")
                    if (got.optBoolean("ok") && settled) {
                        // The trade runs in the window's own scope, not this
                        // effect's: this effect is keyed on phase, so setting
                        // it below cancels this coroutine - and with it, when
                        // the trade ran here, the trade, leaving the window on
                        // "Signed in as" for good.
                        val session = got.optString("session")
                        heard = got.optString("email")
                        phase = "finishing"
                        loading = true
                        scope.launch {
                            val r = finish(session, heard)
                            if (r.ok) {
                                phase = "done"
                                WebStorage.getInstance().deleteAllData()
                                CookieManager.getInstance().removeAllCookies(null)
                                onDone(r.text.ifEmpty { "Signed in to Firefox VPN." })
                                onClose()
                            } else {
                                error = r.text.ifEmpty { "That sign-in did not go through. Try again." }
                                loading = false
                                // Left on the page, which still holds the
                                // account: the next look would only trade it
                                // again.
                                phase = "failed"
                            }
                        }
                        return@LaunchedEffect
                    }
                }
            }
            delay(1000)
        }
    }

    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxSize().background(Tone.bg)) {
            Row(
                Modifier.fillMaxWidth().background(Tone.card).padding(horizontal = 6.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier.size(44.dp).clip(CircleShape).press(shape = CircleShape, sink = true) { onClose() },
                    contentAlignment = Alignment.Center,
                ) { Icon(Glyph.x, "Cancel", Modifier.size(22.dp), tint = Tone.textMuted) }
                Spacer(Modifier.width(2.dp))
                Icon(Glyph.firefox, null, Modifier.size(18.dp), tint = Tone.firefox)
                Spacer(Modifier.width(8.dp))
                Text(
                    when (phase) {
                        "finishing" -> if (heard.isEmpty()) "Getting your pass…" else "Signed in as $heard"
                        else -> "Sign in to Firefox"
                    },
                    style = Type.rowName.copy(fontSize = 16.sp), modifier = Modifier.weight(1f),
                )
            }

            if (loading) LinearProgressIndicator(
                Modifier.fillMaxWidth().height(2.dp), color = Tone.firefox, trackColor = Tone.card)

            error?.let {
                SaidLine(it, bad = true, modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp))
            }

            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                if (phase == "page" || phase == "finishing" || phase == "failed") {
                    AndroidView(
                        modifier = Modifier.fillMaxSize(),
                        factory = { ctx ->
                            WebView(ctx).apply {
                                webView = this
                                settings.javaScriptEnabled = true
                                settings.domStorageEnabled = true
                                webViewClient = object : WebViewClient() {
                                    override fun onPageStarted(view: WebView?, u: String?, favicon: android.graphics.Bitmap?) {
                                        if (phase == "page") loading = true
                                    }
                                    override fun onReceivedError(
                                        view: WebView?, request: WebResourceRequest?, err: WebResourceError?,
                                    ) {
                                        if (request?.isForMainFrame != true) return
                                        loading = false
                                        error = if (lent) {
                                            "Mozilla's page did not load through Relay. " +
                                                "Check the connection, then reopen the sign-in."
                                        } else {
                                            "Mozilla's page did not load on this line. Connect Relay " +
                                                "first (through any provider), then reopen the " +
                                                "sign-in - the page will go through it."
                                        }
                                    }
                                    override fun onPageFinished(view: WebView?, u: String?) {
                                        if (phase == "page") loading = false
                                    }
                                }
                                loadUrl(SIGN_IN)
                            }
                        },
                    )
                }
                if (phase == "starting") CircularProgressIndicator(color = Tone.firefox)
            }
        }
    }
}
