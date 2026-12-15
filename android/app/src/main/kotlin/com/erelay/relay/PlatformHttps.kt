package com.erelay.relay

import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.Proxy
import java.net.URL

/**
 * The phone's own HTTPS, lent to the Go core for Firefox Accounts.
 *
 * Fastly, in front of api.accounts.firefox.com, answers Go's TLS client with
 * an empty 406 - a challenge for browsers - on the token calls, so a sign-in
 * found its account on Mozilla's page and then hung trading it, and could
 * never have renewed a pass. The platform's client gets Mozilla's own answer,
 * as Python's does on the desktop. The core still decides the route: [request] is
 * handed a loopback proxy onto the connection that is up, or none.
 *
 * Blocking; the core calls it off the main thread.
 */
object PlatformHttps : relay.FirefoxHTTPS {

    override fun request(
        method: String, url: String, headers: String, body: String, proxy: String, timeoutMs: Long,
    ): String = try {
        val route = proxy.substringBeforeLast(':', "").takeIf { it.isNotEmpty() }?.let { host ->
            Proxy(Proxy.Type.HTTP, InetSocketAddress(host, proxy.substringAfterLast(':').toInt()))
        }
        val u = URL(url)
        val c = (if (route != null) u.openConnection(route) else u.openConnection()) as HttpURLConnection
        try {
            val wait = timeoutMs.coerceIn(1000L, Int.MAX_VALUE.toLong()).toInt()
            c.connectTimeout = wait
            c.readTimeout = wait
            c.requestMethod = method
            c.instanceFollowRedirects = false
            c.useCaches = false
            val head = JSONObject(headers.ifEmpty { "{}" })
            head.keys().forEach { c.setRequestProperty(it, head.optString(it)) }
            if (body.isNotEmpty()) {
                val bytes = body.toByteArray(Charsets.UTF_8)
                c.doOutput = true
                c.setFixedLengthStreamingMode(bytes.size)
                c.outputStream.use { it.write(bytes) }
            }
            val status = c.responseCode
            val stream = if (status >= 400) c.errorStream else c.inputStream
            val text = stream?.use { it.readBytes().toString(Charsets.UTF_8) }.orEmpty()
            JSONObject().put("status", status).put("body", text).toString()
        } finally {
            c.disconnect()
        }
    } catch (e: IOException) {
        JSONObject().put("error", e.message ?: e.javaClass.simpleName).toString()
    } catch (e: RuntimeException) {
        JSONObject().put("error", e.message ?: e.javaClass.simpleName).toString()
    }
}
