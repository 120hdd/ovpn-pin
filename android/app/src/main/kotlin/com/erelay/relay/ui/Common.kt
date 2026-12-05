package com.erelay.relay.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.foundation.layout.widthIn
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.composed
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.graphics.drawOutline
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.foundation.text.TextAutoSize
import androidx.compose.foundation.text.modifiers.TextAutoSizeLayoutScope
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.TextMeasurer
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.erelay.relay.ui.theme.Mono
import com.erelay.relay.ui.theme.Shape
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type

/** A click with no ripple: the desktop's controls light up on their own. */
/** The look-and-feel settings, for controls deep in the tree that answer to them. */
val LocalFeel = androidx.compose.runtime.compositionLocalOf { com.erelay.relay.data.Feel() }

fun Modifier.tap(enabled: Boolean = true, onClick: () -> Unit): Modifier =
    press(enabled = enabled, onClick = onClick)

/**
 * A touch that answers. While a finger is down the control lights up - a
 * white wash over its own [shape] - and with [sink] it gives a little under
 * the finger and springs back, the way a physical key does. A short haptic
 * tick confirms the press landed.
 *
 * Put it first in a button's modifier chain, so the sink scales the whole
 * control - background, border and all - rather than only what is inside it.
 */
fun Modifier.press(
    enabled: Boolean = true,
    shape: androidx.compose.ui.graphics.Shape = androidx.compose.ui.graphics.RectangleShape,
    sink: Boolean = false,
    feel: HapticFeedbackType? = HapticFeedbackType.ContextClick,
    source: MutableInteractionSource? = null,
    onClick: () -> Unit,
): Modifier = composed {
    val source = source ?: remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    val haptics = LocalHapticFeedback.current
    val buzz = LocalFeel.current.haptics
    // In fast, out slow: the light should be there the instant the finger
    // is, and fade rather than blink off when it lifts.
    val lit by animateFloatAsState(if (pressed && enabled) 1f else 0f,
        tween(if (pressed) 40 else 280), label = "lit")
    val scale by animateFloatAsState(if (pressed && enabled && sink) 0.965f else 1f,
        spring(dampingRatio = 0.55f, stiffness = Spring.StiffnessMediumLow), label = "sink")
    this
        .graphicsLayer {
            scaleX = scale
            scaleY = scale
        }
        .drawWithContent {
            drawContent()
            if (lit > 0.01f) {
                drawOutline(shape.createOutline(size, layoutDirection, this),
                    Tone.wash.copy(alpha = (if (Tone.light) 0.06f else 0.09f) * lit))
            }
        }
        .clickable(source, indication = null, enabled = enabled) {
            if (buzz) feel?.let { haptics.performHapticFeedback(it) }
            onClick()
        }
}

/** The page behind everything: near-black with the faint violet light at the top. */
@Composable
fun Backdrop(content: @Composable () -> Unit) {
    Box(
        Modifier
            .fillMaxSize()
            .background(Tone.bg)
            .background(Brush.radialGradient(
                listOf(Tone.glow, Color.Transparent),
                center = androidx.compose.ui.geometry.Offset(540f, 0f), radius = 1400f)),
    ) { content() }
}

/**
 * A full-screen sheet, the desktop's dialogs: rises 12dp while fading in,
 * sinks 10 on the way out. Kicker over title, a close button, and a back
 * arrow when there is somewhere to go back to.
 */
@Composable
fun Sheet(
    open: Boolean,
    kicker: String,
    title: String,
    onClose: () -> Unit,
    onBack: (() -> Unit)? = null,
    scroll: Boolean = true,
    content: @Composable ColumnScope.() -> Unit,
) {
    AnimatedVisibility(
        visible = open,
        enter = fadeIn(tween(Shape.ENTER_MS, easing = Shape.ease)) +
            slideInVertically(tween(Shape.ENTER_MS, easing = Shape.ease)) { it / 60 },
        exit = fadeOut(tween(Shape.SINK_MS)) +
            slideOutVertically(tween(Shape.SINK_MS)) { it / 70 },
    ) {
        BackHandler { (onBack ?: onClose)() }
        Backdrop {
            // On a tablet the sheet stands in a column down the middle rather
            // than stretching a list of rows across the whole screen.
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
            Column(Modifier.widthIn(max = CONTENT_MAX).fillMaxSize().statusBarsPadding().navigationBarsPadding()) {
                // The desktop's bar: back in a small square, the title big,
                // close in a ring. A kicker only where the desktop has one -
                // the location list's RELAY NETWORK - and none in settings.
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 64.dp)
                        .padding(start = 16.dp, end = 16.dp, top = 10.dp, bottom = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    if (onBack != null) {
                        Box(
                            Modifier.size(36.dp)
                                .press(shape = RoundedCornerShape(10.dp), sink = true, onClick = onBack)
                                .clip(RoundedCornerShape(10.dp)).background(Tone.card),
                            contentAlignment = Alignment.Center,
                        ) { Icon(Glyph.chevLeft, "Back", Modifier.size(17.dp), tint = Tone.textMuted) }
                        Spacer(Modifier.width(14.dp))
                    }
                    Column(Modifier.weight(1f)) {
                        if (kicker.isNotEmpty()) {
                            Text(kicker.uppercase(), style = Type.kicker.copy(fontSize = 9.5.sp))
                            Spacer(Modifier.height(1.dp))
                        }
                        Text(title, style = Type.title.copy(fontSize = 21.sp), maxLines = 1,
                            overflow = TextOverflow.Ellipsis)
                    }
                    RoundClose(onClose)
                }
                val body = Modifier.fillMaxWidth().weight(1f)
                if (scroll) {
                    Column(body.verticalScroll(rememberScrollState()).padding(horizontal = 16.dp)
                        .padding(top = 4.dp, bottom = 24.dp), content = content)
                } else {
                    Column(body, content = content)
                }
            }
            }
        }
    }
}

/** The desktop's close: a ring with an x in it, at the end of every sheet's bar. */
@Composable
fun RoundClose(onClose: () -> Unit) {
    Box(
        Modifier.size(40.dp)
            .press(shape = CircleShape, sink = true, onClick = onClose)
            .clip(CircleShape)
            .background(Tone.card)
            .border(1.5.dp, Tone.wash.copy(alpha = 0.16f), CircleShape),
        contentAlignment = Alignment.Center,
    ) { Icon(Glyph.x, "Close", Modifier.size(17.dp), tint = Tone.textMuted) }
}

/** A caption over a card: CONNECTION, SERVERS, APP. `.setcap`. */
@Composable
fun SetCap(text: String, modifier: Modifier = Modifier, end: String? = null) {
    Row(modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, top = 18.dp, bottom = 8.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Text(text.uppercase(), style = Type.cap, modifier = Modifier.weight(1f))
        if (end != null) Text(end, style = Type.cap.copy(fontFamily = Mono, letterSpacing = 0.sp))
    }
}

/** One flat card of rows split by hairlines. `.setgroup` / `.scard`. */
@Composable
fun SetGroup(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier.fillMaxWidth().clip(RoundedCornerShape(14.dp)).background(Tone.card),
        content = content,
    )
}

/** The hairline between two rows of a [SetGroup]. */
@Composable
fun RowLine() {
    Box(Modifier.fillMaxWidth().height(1.dp).background(Tone.line))
}

/**
 * A row of a settings card, `.srow`: a teal icon, the name over a line of
 * what it holds, a tag (a count) and a chevron. [end] replaces the chevron -
 * a switch, a button.
 */
@Composable
fun SRow(
    title: String,
    note: String? = null,
    icon: ImageVector? = null,
    tag: String? = null,
    tagTeal: Boolean = false,
    iconTint: Color = Tone.teal,
    titleColor: Color = Tone.text,
    end: (@Composable RowScope.() -> Unit)? = null,
    onClick: (() -> Unit)? = null,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .then(if (onClick != null) Modifier.press(onClick = onClick) else Modifier)
            .padding(horizontal = 14.dp, vertical = 14.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) {
            Icon(icon, null, Modifier.size(20.dp), tint = iconTint)
            Spacer(Modifier.width(14.dp))
        }
        Column(Modifier.weight(1f)) {
            Text(title, style = Type.rowName.copy(color = titleColor))
            if (!note.isNullOrEmpty()) {
                Spacer(Modifier.height(2.dp))
                Text(note, style = Type.rowNote, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        }
        if (tag != null) {
            Spacer(Modifier.width(8.dp))
            Tag(tag, teal = tagTeal)
        }
        if (end != null) {
            Spacer(Modifier.width(10.dp))
            end()
        } else if (onClick != null) {
            Spacer(Modifier.width(8.dp))
            Icon(Glyph.chevRight, null, Modifier.size(15.dp), tint = Tone.textOff)
        }
    }
}

/** A count or a state on a row, in a small square: `.setrow__tag`. */
@Composable
fun Tag(text: String, teal: Boolean = false, color: Color? = null) {
    val c = color ?: if (teal) Tone.teal else Tone.textMuted
    Text(text, style = TextStyle(fontFamily = Mono, fontWeight = FontWeight.W500, fontSize = 11.5.sp, color = c),
        maxLines = 1, softWrap = false,
        modifier = Modifier.clip(RoundedCornerShape(7.dp))
            .background(if (teal || color != null) c.copy(alpha = 0.13f) else Tone.card2)
            .padding(horizontal = 8.dp, vertical = 3.dp))
}

/** As wide as a screen's content gets: a large phone's width, and a little more. */
val CONTENT_MAX = 600.dp

@Composable
fun IconButton(
    icon: ImageVector, label: String, onClick: () -> Unit,
    quiet: Boolean = false, ringed: Boolean = false, tint: Color = Tone.textMuted,
    size: Dp = 48.dp, enabled: Boolean = true,
) {
    Box(
        Modifier
            .size(size)
            .press(enabled, RoundedCornerShape(12.dp), sink = true, onClick = onClick)
            .clip(RoundedCornerShape(12.dp))
            .then(if (ringed) Modifier.border(1.5.dp, Tone.focus.copy(alpha = 0.8f), RoundedCornerShape(12.dp))
                  else Modifier),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, label, Modifier.size(18.dp),
            tint = if (enabled) tint else tint.copy(alpha = 0.4f))
    }
}

/** A pane: the rounded, bordered block every settings screen is made of. */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun Pane(
    modifier: Modifier = Modifier,
    icon: ImageVector? = null,
    title: String? = null,
    pill: String? = null,
    pillGood: Boolean = true,
    help: String? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    // The desktop's flat card: a wash over the page, no border, no shadow.
    Column(
        modifier
            .fillMaxWidth()
            .padding(vertical = 4.dp)
            .clip(RoundedCornerShape(14.dp))
            .background(Tone.card)
            .padding(14.dp),
    ) {
        if (title != null) {
            // The pill sits at the end of the title's line while both fit,
            // and goes under it when they do not - squeezed in beside it,
            // a long one left the title a letter wide.
            FlowRow(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(6.dp),
                itemVerticalAlignment = Alignment.CenterVertically) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (icon != null) {
                        Icon(icon, null, Modifier.size(20.dp), tint = Tone.teal)
                        Spacer(Modifier.width(14.dp))
                    }
                    Text(title, style = Type.rowName, modifier = Modifier.weight(1f, fill = false))
                    if (help != null) InfoTip(help)
                }
                if (pill != null) {
                    Spacer(Modifier.weight(1f))
                    Pill(pill, good = pillGood)
                }
            }
            Spacer(Modifier.height(10.dp))
        }
        content()
    }
}

@Composable
fun Pill(text: String, good: Boolean = true, dot: Boolean = false,
         color: androidx.compose.ui.graphics.Color? = null) {
    val c = color ?: if (good) Tone.teal else Tone.textMuted
    Row(
        Modifier
            .clip(RoundedCornerShape(7.dp))
            .background(if (good || color != null) c.copy(alpha = 0.13f) else Tone.card2)
            .padding(horizontal = 8.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (dot) {
            Box(Modifier.size(5.dp).clip(CircleShape).background(c))
            Spacer(Modifier.width(6.dp))
        }
        // A pill is one word or two; broken over two lines it reads as two
        // pills. The title beside it gives way instead.
        Text(text, style = Type.eyebrow.copy(color = c, fontSize = 11.5.sp, letterSpacing = 0.sp,
            fontWeight = FontWeight.W700), maxLines = 1, softWrap = false)
    }
}

/** The quiet button: a dark control with a hairline border. */
@Composable
fun Btn(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    strong: Boolean = false,
    danger: Boolean = false,
    icon: ImageVector? = null,
) {
    val bg = when {
        strong -> Tone.teal
        else -> Tone.card2
    }
    val fg = when {
        strong -> Tone.tealInk
        danger -> Tone.fail
        else -> Tone.text
    }
    Row(
        modifier
            .heightIn(min = 42.dp)
            .press(enabled, RoundedCornerShape(10.dp), sink = true, onClick = onClick)
            .clip(RoundedCornerShape(10.dp))
            .background(if (enabled) bg else bg.copy(alpha = bg.alpha * 0.45f))
            .padding(horizontal = 16.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center,
    ) {
        if (icon != null) {
            Icon(icon, null, Modifier.size(16.dp), tint = if (enabled) fg else fg.copy(alpha = 0.5f))
            Spacer(Modifier.width(8.dp))
        }
        // Two lines, broken between words, before it gets smaller: one line
        // with a large font setting cut "Windscribe" off at "Windsc".
        androidx.compose.foundation.text.BasicText(text, style = Type.button.copy(fontSize = 14.sp,
            fontWeight = FontWeight.W700,
            color = if (enabled) fg else fg.copy(alpha = 0.5f), textAlign = TextAlign.Center),
            maxLines = 2, modifier = Modifier.weight(1f, fill = false),
            autoSize = FitText(14.sp, floor = 10.dp))
    }
}

/**
 * The desktop's segment: options in a dark track, a pill sliding under the chosen one.
 *
 * Every label is set in one size, the largest that fits them all - on one
 * line if it can, and then on two, broken between words, never inside one.
 * A narrow phone with a large font setting had "Your server" running into
 * "Server + exit", which ran off the end: a size floor in sp grows with the
 * font setting, so the floor here is in dp and the track grows a line instead.
 */
@Composable
fun <T> Segment(options: List<T>, chosen: T, label: (T) -> String, onPick: (T) -> Unit,
                modifier: Modifier = Modifier, enabled: Boolean = true) {
    val at by animateFloatAsState(options.indexOf(chosen).coerceAtLeast(0).toFloat(),
        tween(300, easing = Shape.swing), label = "seg")
    BoxWithConstraints(
        modifier
            .fillMaxWidth()
            .heightIn(min = 40.dp)
            .clip(RoundedCornerShape(10.dp))
            .background(Tone.card2)
            .padding(2.dp),
    ) {
        val inset = 5.dp
        val base = Type.button.copy(fontSize = 13.sp, fontWeight = FontWeight.W600, textAlign = TextAlign.Center)
        val measurer = rememberTextMeasurer()
        val density = LocalDensity.current
        val labels = options.map(label)
        val cell = with(density) { (maxWidth / options.size - inset * 2).roundToPx().coerceAtLeast(1) }
        val fit = remember(labels, cell, density) { fitLabels(measurer, labels, base, cell, density) }
        Row(
            Modifier
                .fillMaxWidth()
                .heightIn(min = 36.dp)
                .drawBehind {
                    val w = size.width / options.size
                    drawRoundRect(Tone.teal, topLeft = androidx.compose.ui.geometry.Offset(w * at, 0f),
                        size = androidx.compose.ui.geometry.Size(w, size.height),
                        cornerRadius = androidx.compose.ui.geometry.CornerRadius(8.dp.toPx()))
                },
            verticalAlignment = Alignment.CenterVertically,
        ) {
            for ((i, o) in options.withIndex()) {
                Box(
                    Modifier.weight(1f).heightIn(min = 36.dp)
                        .press(enabled, RoundedCornerShape(8.dp), feel = HapticFeedbackType.SegmentTick) {
                            if (o != chosen) onPick(o)
                        }
                        .padding(horizontal = inset, vertical = 4.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(labels[i], style = base.copy(fontSize = fit.size, lineHeight = 1.15.em,
                        color = if (o == chosen) Tone.tealInk else Tone.textMuted),
                        maxLines = fit.lines, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}

/** The size and line count a row of labels is set in: see [Segment]. */
private data class LabelFit(val size: TextUnit, val lines: Int)

private fun fitLabels(
    measurer: TextMeasurer, labels: List<String>, style: TextStyle, width: Int, density: Density,
): LabelFit {
    val max = style.fontSize.value
    // 9dp, whatever the font setting: below that a label is not read.
    val floor = minOf(max, 9f / density.fontScale)
    fun fits(size: Float, lines: Int) = labels.all { text ->
        val r = measurer.measure(text, style.copy(fontSize = size.sp, lineHeight = 1.15.em),
            maxLines = lines, constraints = Constraints(maxWidth = width), density = density)
        !r.hasVisualOverflow && !r.breaksWord(text)
    }
    // One line while the labels keep most of their size; past that two lines
    // read better than small print.
    var s = max
    while (s >= max * 0.8f) {
        if (fits(s, 1)) return LabelFit(s.sp, 1)
        s -= 0.5f
    }
    s = max
    while (s >= floor) {
        if (fits(s, 2)) return LabelFit(s.sp, 2)
        s -= 0.5f
    }
    return LabelFit(floor.sp, 2)
}

/** Whether a line of this layout ends inside a word, breaking it in two. */
private fun TextLayoutResult.breaksWord(text: CharSequence) = (0 until lineCount - 1).any { line ->
    val end = getLineEnd(line)
    text.getOrNull(end - 1)?.isLetterOrDigit() == true && text.getOrNull(end)?.isLetterOrDigit() == true
}

/**
 * Text that steps down from [max] until it fits its lines with no word broken
 * in two, but not below [floor]. The floor is in dp, not sp: one in sp grows
 * with the phone's font setting, and at twice the size it no longer fits
 * anything - the text was cut off at the floor instead of shrinking past it.
 */
data class FitText(val max: TextUnit, val floor: Dp, val step: TextUnit = 0.5.sp) : TextAutoSize {
    override fun TextAutoSizeLayoutScope.getFontSize(constraints: Constraints, text: AnnotatedString): TextUnit {
        val least = minOf(max.value, floor.value / fontScale)
        var s = max.value
        while (s > least) {
            val r = performLayout(constraints, text, s.sp)
            if (!r.hasVisualOverflow && !r.breaksWord(text)) return s.sp
            s -= step.value
        }
        return least.sp
    }
}

@Composable
fun Toggle(on: Boolean, onChange: (Boolean) -> Unit, enabled: Boolean = true) {
    // .toggle in #prefs: a teal track with a dark knob when on, a wash with
    // a pale one when off.
    val x by animateDpAsState(if (on) 18.dp else 0.dp, tween(200, easing = Shape.swing), label = "toggle")
    Box(
        Modifier
            .size(width = 42.dp, height = 24.dp)
            .press(enabled, CircleShape, sink = true,
                feel = if (on) HapticFeedbackType.ToggleOff else HapticFeedbackType.ToggleOn) { onChange(!on) }
            .clip(CircleShape)
            .background(if (on) Tone.teal else Tone.wash.copy(alpha = 0.13f))
            .alpha(if (enabled) 1f else 0.45f)
            .padding(3.dp),
    ) {
        Box(Modifier.offset(x = x).size(18.dp).clip(CircleShape)
            .background(if (on) Tone.tealInk else Color(0xFFC9CCD2)))
    }
}

/** A labelled row with a toggle at the end, and its explanation behind an (i). */
@Composable
fun ToggleRow(title: String, help: String?, on: Boolean, onChange: (Boolean) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        // The words wrap in what the switch leaves them; the switch is
        // never the thing pushed off the edge.
        Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically) {
            Text(title, style = Type.rowName, modifier = Modifier.weight(1f, fill = false))
            if (help != null) InfoTip(help)
        }
        Spacer(Modifier.width(8.dp))
        Toggle(on, onChange)
    }
}

@Composable
fun Field(
    value: String,
    onChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    secret: Boolean = false,
    mono: Boolean = false,
    keyboard: KeyboardType = KeyboardType.Text,
) {
    var shown by remember { mutableStateOf(false) }
    var focused by remember { mutableStateOf(false) }
    Row(
        modifier
            .fillMaxWidth()
            .heightIn(min = 44.dp)
            .clip(RoundedCornerShape(10.dp))
            .background(Tone.card2)
            .border(1.dp, if (focused) Tone.teal else Color.Transparent, RoundedCornerShape(10.dp))
            .padding(start = 14.dp, end = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val style = (if (mono) TextStyle(fontFamily = Mono) else Type.body).copy(color = Tone.text)
        Box(Modifier.weight(1f).padding(vertical = 11.dp)
            .onFocusChanged { focused = it.hasFocus }) {
            if (value.isEmpty()) Text(placeholder, style = style.copy(color = Tone.textOff))
            BasicTextField(
                value = value, onValueChange = onChange, singleLine = true, textStyle = style,
                cursorBrush = SolidColor(Tone.ok),
                visualTransformation = if (secret && !shown) PasswordVisualTransformation()
                    else VisualTransformation.None,
                keyboardOptions = KeyboardOptions(keyboardType =
                    if (secret) KeyboardType.Password else keyboard, autoCorrectEnabled = false),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (secret) {
            IconButton(if (shown) Glyph.eyeOff else Glyph.eye, if (shown) "Hide" else "Show",
                { shown = !shown }, quiet = true, size = 36.dp)
        } else {
            Spacer(Modifier.width(8.dp))
        }
    }
}

/** A line said in answer to something: muted, or the fail colour when it is bad news. */
@Composable
fun SaidLine(text: String, bad: Boolean = false, modifier: Modifier = Modifier) {
    if (text.isEmpty()) return
    Text(text, style = Type.small.copy(color = if (bad) Tone.fail else Tone.textMuted),
        modifier = modifier.padding(top = 8.dp))
}

@Composable
fun Divider() {
    Box(Modifier.fillMaxWidth().height(1.dp).background(Tone.line))
}

/**
 * An (i) that opens the explanation of the thing beside it. The words used to
 * sit under every option as a paragraph; now they wait to be asked for, and
 * the screen shows the options.
 *
 * The card opens under the button, kept inside the window with a 16dp
 * margin whichever side of the screen the button is on, and goes when
 * anything outside it is touched.
 */
@Composable
fun InfoTip(
    text: String, modifier: Modifier = Modifier,
    /** Another mark for the button - an alert for an error's reason. */
    icon: ImageVector = Glyph.info, tint: Color? = null, label: String = "What is this?",
) {
    var open by remember { mutableStateOf(false) }
    Box(modifier) {
        IconButton(icon, label, { open = !open }, size = 36.dp,
            tint = tint ?: if (open) Tone.ok else Tone.textOff)
        if (open) {
            val margin = with(androidx.compose.ui.platform.LocalDensity.current) { 16.dp.roundToPx() }
            androidx.compose.ui.window.Popup(
                popupPositionProvider = remember(margin) { BelowAnchor(margin) },
                onDismissRequest = { open = false },
                properties = androidx.compose.ui.window.PopupProperties(focusable = true),
            ) {
                val shown = remember { androidx.compose.animation.core.MutableTransitionState(false) }
                    .apply { targetState = true }
                AnimatedVisibility(shown,
                    enter = fadeIn(tween(Shape.ENTER_MS, easing = Shape.ease)) +
                        androidx.compose.animation.scaleIn(tween(Shape.ENTER_MS, easing = Shape.ease),
                            initialScale = 0.94f)) {
                    Box(
                        Modifier
                            .widthIn(max = 320.dp)
                            .shadow(18.dp, RoundedCornerShape(14.dp))
                            .clip(RoundedCornerShape(14.dp))
                            .background(Tone.controlActive)
                            .border(1.dp, Tone.ok.copy(alpha = 0.25f), RoundedCornerShape(14.dp))
                            .tap { open = false }
                            .padding(horizontal = 16.dp, vertical = 14.dp),
                    ) {
                        Text(text, style = Type.body.copy(color = Tone.text))
                    }
                }
            }
        }
    }
}

/** Under the anchor, nudged sideways to stay inside the window. */
private class BelowAnchor(private val margin: Int) : androidx.compose.ui.window.PopupPositionProvider {
    override fun calculatePosition(
        anchorBounds: androidx.compose.ui.unit.IntRect,
        windowSize: androidx.compose.ui.unit.IntSize,
        layoutDirection: androidx.compose.ui.unit.LayoutDirection,
        popupContentSize: androidx.compose.ui.unit.IntSize,
    ): androidx.compose.ui.unit.IntOffset {
        val centred = anchorBounds.center.x - popupContentSize.width / 2
        val x = centred.coerceIn(margin, (windowSize.width - popupContentSize.width - margin).coerceAtLeast(margin))
        val below = anchorBounds.bottom + margin / 4
        val y = if (below + popupContentSize.height <= windowSize.height - margin) below
            else (anchorBounds.top - popupContentSize.height - margin / 4).coerceAtLeast(margin)
        return androidx.compose.ui.unit.IntOffset(x, y)
    }
}

/** The rows of the settings menu: a title, a line under it, a chevron. */
@Composable
fun MenuRow(title: String, note: String, onClick: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val pressed by source.collectIsPressedAsState()
    val nudge by androidx.compose.animation.core.animateDpAsState(if (pressed) 4.dp else 0.dp,
        spring(dampingRatio = 0.5f, stiffness = Spring.StiffnessMedium), label = "nudge")
    val tint by androidx.compose.animation.animateColorAsState(
        if (pressed) Tone.ok else Tone.textOff, tween(if (pressed) 60 else 300), label = "chev")
    Row(
        Modifier
            .fillMaxWidth()
            .press(source = source, onClick = onClick)
            .background(Tone.ok.copy(alpha = if (pressed) 0.05f else 0f))
            .padding(horizontal = 16.dp, vertical = 18.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, style = Type.strong)
            Spacer(Modifier.height(4.dp))
            Text(note, style = Type.small.copy(color = Tone.textMuted))
        }
        Icon(Glyph.chevRight, null, Modifier.offset(x = nudge).size(16.dp), tint = tint)
    }
}

@Composable
fun RowScope.Grow() = Spacer(Modifier.weight(1f))

@Composable
fun ButtonRow(content: @Composable RowScope.() -> Unit) {
    Row(Modifier.fillMaxWidth().padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically, content = content)
}
