package com.erelay.relay.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathFillType
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.unit.dp

/*
 * The desktop's icon sprite (Lucide, ISC licence - app/ui/LUCIDE-LICENSE.txt),
 * as vectors. The path data is copied out of index.html's <symbol>s unchanged,
 * so a glyph changed there can be found here by its id.
 */

private fun circle(cx: Float, cy: Float, r: Float) =
    "M${cx - r} ${cy}a$r $r 0 1 0 ${2 * r} 0a$r $r 0 1 0 ${-2 * r} 0"

private fun rect(x: Float, y: Float, w: Float, h: Float, rx: Float) =
    "M${x + rx} ${y}h${w - 2 * rx}a$rx $rx 0 0 1 $rx ${rx}v${h - 2 * rx}" +
        "a$rx $rx 0 0 1 ${-rx} ${rx}h${-(w - 2 * rx)}a$rx $rx 0 0 1 ${-rx} ${-rx}" +
        "v${-(h - 2 * rx)}a$rx $rx 0 0 1 $rx ${-rx}z"

/** A Lucide glyph: 24-unit box, 2-unit round stroke, no fill. */
private fun stroke(name: String, vararg paths: String, box: Float = 24f) =
    ImageVector.Builder(name, 24.dp, 24.dp, box, box).apply {
        for (d in paths) {
            addPath(
                pathData = PathParser().parsePathString(d).toNodes(),
                stroke = SolidColor(Color.Black),
                strokeLineWidth = 2f * box / 24f,
                strokeLineCap = StrokeCap.Round,
                strokeLineJoin = StrokeJoin.Round,
            )
        }
    }.build()

private fun filled(name: String, box: Float, vararg paths: Pair<String, Float>) =
    ImageVector.Builder(name, 24.dp, 24.dp, box, box).apply {
        for ((d, alpha) in paths) {
            addPath(
                pathData = PathParser().parsePathString(d).toNodes(),
                fill = SolidColor(Color.Black),
                fillAlpha = alpha,
                pathFillType = PathFillType.EvenOdd,
            )
        }
    }.build()

object Glyph {
    val settings = stroke("settings", "M14 17H5", "M19 7h-9", circle(17f, 17f, 3f), circle(7f, 7f, 3f))
    val key = stroke("key",
        "M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z",
        circle(16.5f, 7.5f, .5f))
    val route = stroke("route", circle(6f, 19f, 3f),
        "M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15", circle(18f, 5f, 3f))
    val folder = stroke("folder",
        "m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2")
    val gauge = stroke("gauge", "m12 14 4-4", "M3.34 19a10 10 0 1 1 17.32 0")
    val info = stroke("info", circle(12f, 12f, 10f), "M12 16v-4", "M12 8h.01")
    val alert = stroke("alert", circle(12f, 12f, 10f), "M12 8v4", "M12 16h.01")
    val eye = stroke("eye",
        "M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0",
        circle(12f, 12f, 3f))
    val eyeOff = stroke("eyeOff",
        "M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49",
        "M14.084 14.158a3 3 0 0 1-4.242-4.242",
        "M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143",
        "m2 2 20 20")
    val search = stroke("search", "m21 21-4.34-4.34", circle(11f, 11f, 8f))
    val tower = stroke("tower", "M4.9 16.1C1 12.2 1 5.8 4.9 1.9", "M7.8 4.7a6.14 6.14 0 0 0-.8 7.5",
        circle(12f, 9f, 2f), "M16.2 4.8c2 2 2.26 5.11.8 7.47", "M19.1 1.9a9.96 9.96 0 0 1 0 14.1",
        "M9.5 18h5", "m8 22 4-11 4 11")
    val check = stroke("check", "M20 6 9 17l-5-5")
    val x = stroke("x", "M18 6 6 18", "m6 6 12 12")
    val chevDown = stroke("chevDown", "m6 9 6 6 6-6")
    val chevRight = stroke("chevRight", "m9 6 6 6-6 6")
    val chevLeft = stroke("chevLeft", "m15 6-6 6 6 6")
    val globe = stroke("globe", circle(12f, 12f, 10f),
        "M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20", "M2 12h20")
    val pin = stroke("pin", "M12 17v5",
        "M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z")
    val activity = stroke("activity",
        "M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2")
    val refresh = stroke("refresh", "M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8", "M21 3v5h-5",
        "M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16", "M8 16H3v5")
    val bolt = stroke("bolt",
        "M4 14a1 1 0 0 1-.78-1.63l9.9-10.2a.5.5 0 0 1 .86.46l-1.92 6.02A1 1 0 0 0 13 10h7a1 1 0 0 1 .78 1.63l-9.9 10.2a.5.5 0 0 1-.86-.46l1.92-6.02A1 1 0 0 0 11 14z")
    val star = stroke("star",
        "M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z")
    val starFilled = filled("starFilled", 24f,
        "M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z" to 1f)
    val arrowDown = stroke("arrowDown", "M6 1.8v8.4", "M2.6 6.8 6 10.2l3.4-3.4", box = 12f)
    val az = stroke("az", "m3 16 4 4 4-4", "M7 4v16", "M15 4h5l-5 6h5", "M15 20v-3.5a2.5 2.5 0 0 1 5 0V20", "M20 18h-5")
    val archive = stroke("archive", rect(2f, 3f, 20f, 5f, 1f),
        "M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8", "M10 12h4")
    val layers = stroke("layers",
        "M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83z",
        "M2 12a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 12",
        "M2 17a1 1 0 0 0 .58.91l8.6 3.91a2 2 0 0 0 1.65 0l8.58-3.9A1 1 0 0 0 22 17")
    val plus = stroke("plus", "M5 12h14", "M12 5v14")
    val minus = stroke("minus", "M5 12h14")
    val copy = stroke("copy", rect(8f, 8f, 14f, 14f, 2f), "M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2")
    val sparkle = stroke("sparkle",
        "M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z")
    val wide = stroke("wide", "M1 7h26M22.5 2.5 27 7l-4.5 4.5", box = 28f)

    // The settings home's and the home card's own, from the same set.
    val user = stroke("user", "M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2", circle(12f, 7f, 4f))
    val wifi = stroke("wifi", "M12 20h.01", "M2 8.82a15 15 0 0 1 20 0", "M5 12.859a10 10 0 0 1 14 0",
        "M8.5 16.429a5 5 0 0 1 7 0")
    val phone = stroke("smartphone", rect(5f, 2f, 14f, 20f, 2f), "M12 18h.01")
    val mapPin = stroke("mapPin",
        "M20 10c0 4.993-5.539 10.193-7.399 11.799a1 1 0 0 1-1.202 0C9.539 20.193 4 14.993 4 10a8 8 0 0 1 16 0",
        circle(12f, 10f, 3f))
    val bell = stroke("bell", "M10.268 21a2 2 0 0 0 3.464 0",
        "M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326")
    val network = stroke("network", rect(16f, 16f, 6f, 6f, 1f), rect(2f, 16f, 6f, 6f, 1f), rect(9f, 2f, 6f, 6f, 1f),
        "M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3", "M12 12V8")
    val port = stroke("ethernetPort",
        "m15 20 3-3h2a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h2l3 3z",
        "M6 8v1", "M10 8v1", "M14 8v1", "M18 8v1")
    val shield = stroke("shield",
        "M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z")
    val swap = stroke("swap", "m16 3 4 4-4 4", "M20 7H4", "m8 21-4-4 4-4", "M4 17h16")

    /** Surfshark's mark, from the same sprite. */
    val surfshark = filled("surfshark", 24f,
        "M11.47 0C7.815.2 6.3 2.293 5.872 3.43c-1.615 4.866-3.127 14.325-3.33 15.662-.201 1.31-.228 2.119-.228 2.119 0 .328.026.705.102 1.059.454 1.286 1.792 2.37 4.768 1.287a192.353 192.353 0 0 0 9.533-4.44c1.387-.807 3.227-2.32 4.236-4.312.404-.807.682-1.716.733-2.65v-.452c-.026-2.295-.052-4.692-.204-7.013 0 0-.125-1.488-.2-2.017-.076-.53-.177-.733-.177-.733C20.626.906 19.693.38 18.71.126 18.23.026 17.7.024 17.095 0Zm4.692 4.44h.252c.277 0 .48.2.48.452V6.53c0 .252-.203.455-.48.455h-.252c-1.589 0-2.875 1.26-2.875 2.8v2.498c0 2.976-2.472 5.37-5.498 5.37h-.254c-.277 0-.478-.2-.478-.452v-1.64c0-.253.226-.454.478-.454h.254c1.589 0 2.875-1.262 2.875-2.8V9.81c0-2.977 2.472-5.373 5.498-5.373z" to 1f)

    /** Windscribe's mark, from the same sprite. */
    val windscribe = filled("windscribe", 40f,
        "M5 20L9.58333 9.58333L20 5L30.4167 9.58333L35 20H30V11.6667H25.8333L23.3333 14.1667V20H16.6667V14.1667L14.1667 11.6667H10V20H5Z" to .4f,
        "M10 11.6666V29.1666H14.5833L20 23.3333L25.4167 29.1666H30V11.6666H25.8333V24.1666L20 17.9166L14.1667 24.1666V11.6666H10Z" to 1f,
        "M32.0833 7.91677L20 2.91677L7.91666 7.91677L2.91666 20.0001L7.91666 32.0834L20 37.0834L32.0833 32.0834L37.0833 20.0001L32.0833 7.91677ZM34.1667 34.1667L20 40L5.83333 34.1667L0 20L5.83333 5.83333L20 0L34.1667 5.83333L40 20L34.1667 34.1667Z" to 1f)

    /**
     * NordVPN's mark, the desktop's #i-nv sprite. Its viewBox starts at
     * y=-4.23, which Compose's viewport cannot express, so the path is drawn
     * inside a group nudged down by that much to sit in a 0-origin box.
     */
    /** Firefox's mark, the desktop's #i-ff sprite (simple-icons' firefoxbrowser). */
    val firefox = ImageVector.Builder("firefox", 24.dp, 24.dp, 24f, 24f).apply {
        addPath(
            pathData = PathParser().parsePathString(
                "M8.824 7.287c.008 0 .004 0 0 0zm-2.8-1.4c.006 0 .003 0 0 0zm16.754 2.161c-.505-1.215-1.53-2.528-" +
                    "2.333-2.943.654 1.283 1.033 2.57 1.177 3.53l.002.02c-1.314-3.278-3.544-4.6-5.366-7.477-.091-.147" +
                    "-.184-.292-.273-.446a3.545 3.545 0 01-.13-.24 2.118 2.118 0 01-.172-.46.03.03 0 00-.027-.03.038." +
                    "038 0 00-.021 0l-.006.001a.037.037 0 00-.01.005L15.624 0c-2.585 1.515-3.657 4.168-3.932 5.856a6." +
                    "197 6.197 0 00-2.305.587.297.297 0 00-.147.37c.057.162.24.24.396.17a5.622 5.622 0 012.008-.523l." +
                    "067-.005a5.847 5.847 0 011.957.222l.095.03a5.816 5.816 0 01.616.228c.08.036.16.073.238.112l.107." +
                    "055a5.835 5.835 0 01.368.211 5.953 5.953 0 012.034 2.104c-.62-.437-1.733-.868-2.803-.681 4.183 2" +
                    ".09 3.06 9.292-2.737 9.02a5.164 5.164 0 01-1.513-.292 4.42 4.42 0 01-.538-.232c-1.42-.735-2.593-" +
                    "2.121-2.74-3.806 0 0 .537-2 3.845-2 .357 0 1.38-.998 1.398-1.287-.005-.095-2.029-.9-2.817-1.677-" +
                    ".422-.416-.622-.616-.8-.767a3.47 3.47 0 00-.301-.227 5.388 5.388 0 01-.032-2.842c-1.195.544-2.12" +
                    "4 1.403-2.8 2.163h-.006c-.46-.584-.428-2.51-.402-2.913-.006-.025-.343.176-.389.206-.406.29-.787." +
                    "616-1.136.974-.397.403-.76.839-1.085 1.303a9.816 9.816 0 00-1.562 3.52c-.003.013-.11.487-.19 1.0" +
                    "73-.013.09-.026.181-.037.272a7.8 7.8 0 00-.069.667l-.002.034-.023.387-.001.06C.386 18.795 5.593 " +
                    "24 12.016 24c5.752 0 10.527-4.176 11.463-9.661.02-.149.035-.298.052-.448.232-1.994-.025-4.09-.75" +
                    "3-5.844z"
            ).toNodes(),
            fill = SolidColor(Color.Black),
        )
    }.build()

    val nordvpn = ImageVector.Builder("nordvpn", 24.dp, 24.dp, 39.461f, 39.461f).apply {
        addGroup(translationY = 4.23f)
        addPath(
            pathData = PathParser().parsePathString(
                "M3.755 31A19.315 19.315 0 0 1 0 19.534C0 8.745 8.834 0 19.73 0c10.898 0 " +
                    "19.731 8.745 19.731 19.534 0 4.284-1.393 8.246-3.755 11.466l-9.477-15.235" +
                    "-.915 1.53.929 4.254-6.512-11.03-4.029 6.732.938 4.298-3.413-5.775L3.755 31Z"
            ).toNodes(),
            fill = SolidColor(Color.Black),
            pathFillType = PathFillType.EvenOdd,
        )
    }.build()
}
