package app.mirrormere.android.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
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
 * Grid photo tile with crisp superimposed star-rating pill ONLY when rating > 0
 * (never renders blank/empty stars on unrated photos).
 */
@Composable
fun PhotoGridTile(
    asset: AssetSummary,
    baseUrl: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val thumbUrl = ApiClientFactory.resolveMediaUrl(baseUrl, asset.gridUrl ?: asset.microUrl)
    val isRejected = asset.flag == "reject"

    Box(
        modifier = modifier
            .aspectRatio(1f)
            .clip(RoundedCornerShape(6.dp))
            .background(MirrormereColors.BgElevated)
            .clickable(onClick = onClick)
            .alpha(if (isRejected) 0.45f else 1f),
    ) {
        if (thumbUrl != null) {
            AsyncImage(
                model = thumbUrl,
                contentDescription = asset.filename,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        }

        // Top-left video duration badge
        if (asset.mediaType == "video") {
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
