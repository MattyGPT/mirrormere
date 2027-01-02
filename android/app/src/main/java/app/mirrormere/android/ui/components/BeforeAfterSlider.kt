package app.mirrormere.android.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.CompareArrows
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.ui.theme.MirrormereColors
import coil3.compose.AsyncImage
import kotlin.math.roundToInt

/**
 * Touch-draggable Before / After split image comparator for Nano Banana AI edits.
 */
@Composable
fun BeforeAfterSlider(
    beforeUrl: String,
    afterUrl: String,
    modifier: Modifier = Modifier,
) {
    var splitFraction by remember { mutableFloatStateOf(0.5f) }
    var holdingOriginal by remember { mutableStateOf(false) }
    val density = LocalDensity.current

    BoxWithConstraints(
        modifier = modifier
            .clip(RoundedCornerShape(10.dp))
            .background(Color.Black)
            .clipToBounds(),
    ) {
        val widthPx = with(density) { maxWidth.toPx() }.coerceAtLeast(1f)
        val effectiveSplit = if (holdingOriginal) 1f else splitFraction
        val dividerX = (widthPx * effectiveSplit).roundToInt()

        // Full "After" (AI Result) image underneath
        AsyncImage(
            model = afterUrl,
            contentDescription = "After AI Edit",
            contentScale = ContentScale.Fit,
            modifier = Modifier.fillMaxSize(),
        )

        // Clipped "Before" (Original) image on the left half
        Box(
            modifier = Modifier
                .fillMaxHeight()
                .width(with(density) { dividerX.toDp() })
                .clip(RectangleShape)
                .clipToBounds(),
        ) {
            AsyncImage(
                model = beforeUrl,
                contentDescription = "Before Original",
                contentScale = ContentScale.Fit,
                modifier = Modifier
                    .fillMaxHeight()
                    .width(this@BoxWithConstraints.maxWidth)
                    .graphicsLayer(),
            )
        }

        // Labels
        Text(
            text = if (holdingOriginal) "Original (Hold)" else "Before",
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            color = Color.White,
            modifier = Modifier
                .align(Alignment.TopStart)
                .padding(8.dp)
                .clip(RoundedCornerShape(6.dp))
                .background(Color.Black.copy(alpha = 0.7f))
                .padding(horizontal = 8.dp, vertical = 3.dp),
        )
        if (!holdingOriginal) {
            Text(
                text = "After (AI)",
                fontSize = 11.sp,
                fontWeight = FontWeight.SemiBold,
                color = Color(0xFF11121A),
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(8.dp)
                    .clip(RoundedCornerShape(6.dp))
                    .background(MirrormereColors.Accent)
                    .padding(horizontal = 8.dp, vertical = 3.dp),
            )
        }

        // Draggable vertical divider + thumb + press-and-hold Original peek
        Box(
            modifier = Modifier
                .fillMaxSize()
                .pointerInput(Unit) {
                    detectTapGestures(
                        onPress = {
                            holdingOriginal = true
                            tryAwaitRelease()
                            holdingOriginal = false
                        },
                    )
                }
                .pointerInput(widthPx) {
                    detectHorizontalDragGestures { change, dragAmount ->
                        change.consume()
                        holdingOriginal = false
                        splitFraction = (splitFraction + dragAmount / widthPx).coerceIn(0.05f, 0.95f)
                    }
                },
        ) {
            if (!holdingOriginal) {
                Box(
                    modifier = Modifier
                        .offset { IntOffset(dividerX - 1, 0) }
                        .fillMaxHeight()
                        .width(2.dp)
                        .background(Color.White),
                )
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .align(Alignment.CenterStart)
                        .offset { IntOffset(dividerX - with(density) { 18.dp.toPx().roundToInt() }, 0) }
                        .size(36.dp)
                        .clip(CircleShape)
                        .background(MirrormereColors.Accent)
                        .border(2.dp, Color.White, CircleShape),
                ) {
                    Icon(
                        imageVector = Icons.AutoMirrored.Filled.CompareArrows,
                        contentDescription = "Drag to compare",
                        tint = Color(0xFF11121A),
                        modifier = Modifier.size(20.dp),
                    )
                }
            }
        }
    }
}
