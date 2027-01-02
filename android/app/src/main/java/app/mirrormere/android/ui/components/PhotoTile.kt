package app.mirrormere.android.ui.components

import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.MotionPhotosOn
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.filled.Videocam
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.ui.theme.MirrormereColors
import coil3.compose.AsyncImage

/**
 * Grid photo tile with:
 * - Crisp superimposed golden star-rating pill ONLY when rating > 0 (never blank stars)
 * - Long-press multi-select support with check ring
 * - Video duration & pick/reject badges
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun PhotoGridTile(
    asset: AssetSummary,
    baseUrl: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    selectionMode: Boolean = false,
    selected: Boolean = false,
    onLongClick: (() -> Unit)? = null,
) {
    val thumbUrl = ApiClientFactory.resolveProxyUrl(
        baseUrl = baseUrl,
        relativeOrAbsolute = asset.gridUrl ?: asset.microUrl,
        editProxyRev = asset.editProxyRev,
    )
    val isRejected = asset.flag == "reject"

    Box(
        modifier = modifier
            .aspectRatio(1f)
            .clip(RoundedCornerShape(6.dp))
            .background(MirrormereColors.BgElevated)
            .then(
                if (selected) {
                    Modifier.border(2.5.dp, MirrormereColors.Accent, RoundedCornerShape(6.dp))
                } else {
                    Modifier
                }
            )
            .combinedClickable(
                onClick = onClick,
                onLongClick = onLongClick,
            )
            .alpha(if (isRejected) 0.45f else 1f),
    ) {
        if (thumbUrl != null) {
            AsyncImage(
                model = thumbUrl,
                contentDescription = asset.filename,
                contentScale = ContentScale.Crop,
                modifier = Modifier
                    .fillMaxSize()
                    .padding(if (selected) 3.dp else 0.dp)
                    .clip(RoundedCornerShape(if (selected) 4.dp else 6.dp)),
            )
        }

        // Top-left selection checkbox (when in multi-select mode) or video badge
        if (selectionMode) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(6.dp)
                    .size(22.dp)
                    .clip(CircleShape)
                    .background(if (selected) MirrormereColors.Accent else Color.Black.copy(alpha = 0.6f))
                    .border(1.5.dp, Color.White, CircleShape),
            ) {
                if (selected) {
                    Icon(
                        imageVector = Icons.Filled.Check,
                        contentDescription = "Selected",
                        tint = Color(0xFF11121A),
                        modifier = Modifier.size(14.dp),
                    )
                }
            }
        } else if (asset.mediaType == "video") {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(3.dp),
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(5.dp)
                    .clip(RoundedCornerShape(4.dp))
                    .background(Color.Black.copy(alpha = 0.72f))
                    .padding(horizontal = 5.dp, vertical = 2.dp),
            ) {
                Icon(
                    imageVector = Icons.Filled.Videocam,
                    contentDescription = "Video",
                    tint = Color.White,
                    modifier = Modifier.size(11.dp),
                )
                val sec = (asset.durationSec ?: 0.0).toInt()
                if (sec > 0) {
                    Text(
                        text = "%d:%02d".format(sec / 60, sec % 60),
                        color = Color.White,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            }
        } else if (asset.hasMotionPhoto || asset.hasLivePhoto) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .align(Alignment.TopStart)
                    .padding(5.dp)
                    .size(20.dp)
                    .clip(CircleShape)
                    .background(Color.Black.copy(alpha = 0.68f)),
            ) {
                Icon(
                    imageVector = Icons.Filled.MotionPhotosOn,
                    contentDescription = if (asset.hasMotionPhoto) "Motion Photo" else "Live Photo",
                    tint = Color.White,
                    modifier = Modifier.size(13.dp),
                )
            }
        }

        // Top-right Pick / Reject badge
        if (asset.flag == "pick" || asset.flag == "reject") {
            val bg = if (asset.flag == "pick") MirrormereColors.Success else MirrormereColors.Danger
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .align(Alignment.TopEnd)
                    .padding(5.dp)
                    .size(18.dp)
                    .clip(CircleShape)
                    .background(bg),
            ) {
                Icon(
                    imageVector = if (asset.flag == "pick") Icons.Filled.Check else Icons.Filled.Close,
                    contentDescription = asset.flag,
                    tint = Color(0xFF11121A),
                    modifier = Modifier.size(12.dp),
                )
            }
        }

        // Bottom-right superimposed Star Rating pill (strictly shown ONLY when rating > 0)
        if (asset.rating > 0) {
            StarRatingPill(
                rating = asset.rating,
                modifier = Modifier
                    .align(Alignment.BottomEnd)
                    .padding(5.dp),
            )
        }
    }
}

@Composable
fun StarRatingPill(
    rating: Int,
    modifier: Modifier = Modifier,
) {
    val count = rating.coerceIn(0, 5)
    if (count <= 0) return

    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(1.dp),
        modifier = modifier
            .clip(RoundedCornerShape(999.dp))
            .background(Color.Black.copy(alpha = 0.75f))
            .border(0.75.dp, Color.White.copy(alpha = 0.18f), RoundedCornerShape(999.dp))
            .padding(horizontal = 5.dp, vertical = 2.dp),
    ) {
        repeat(count) {
            Icon(
                imageVector = Icons.Filled.Star,
                contentDescription = null,
                tint = MirrormereColors.StarGold,
                modifier = Modifier.size(11.dp),
            )
        }
    }
}
