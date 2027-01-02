package app.mirrormere.android.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.DriveFileMove
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.CreateNewFolder
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.FolderNode
import app.mirrormere.android.data.model.FolderSearchHit
import app.mirrormere.android.data.model.FolderSuggestionOut
import app.mirrormere.android.data.model.LibraryFolderRoot
import app.mirrormere.android.ui.theme.MirrormereColors
import kotlinx.coroutines.delay

private data class FlatFolderEntry(
    val libraryId: Int,
    val libraryName: String,
    val path: String,
    val name: String,
    val totalCount: Int,
    val matchReason: String? = null,
)

private fun flattenFolderNodes(
    libraryId: Int,
    libraryName: String,
    nodes: List<FolderNode>,
    out: MutableList<FlatFolderEntry>,
) {
    for (node in nodes) {
        if (node.path.isNotBlank()) {
            out.add(
                FlatFolderEntry(
                    libraryId = libraryId,
                    libraryName = libraryName,
                    path = node.path,
                    name = node.name,
                    totalCount = node.totalCount,
                ),
            )
        }
        if (node.children.isNotEmpty()) {
            flattenFolderNodes(libraryId, libraryName, node.children, out)
        }
    }
}

private fun findChildrenAtPath(root: LibraryFolderRoot?, path: String): List<FolderNode> {
    if (root == null) return emptyList()
    if (path.isBlank()) return root.children
    fun walk(nodes: List<FolderNode>): List<FolderNode>? {
        for (n in nodes) {
            if (n.path == path) return n.children
            if (path.startsWith(n.path + "/")) {
                return walk(n.children)
            }
        }
        return null
    }
    return walk(root.children) ?: emptyList()
}

private fun FolderSearchHit.toFlatEntry(): FlatFolderEntry = FlatFolderEntry(
    libraryId = libraryId,
    libraryName = libraryName,
    path = folderPath,
    name = leafName.ifBlank { folderPath.substringAfterLast('/') },
    totalCount = assetCount,
    matchReason = matchReason,
)

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun FolderPickerSheet(
    api: MirrormereApi,
    targetLibraryId: Int,
    itemCount: Int,
    initialSuggestion: FolderSuggestionOut? = null,
    cachedRoot: LibraryFolderRoot? = null,
    onLoadedRoot: (LibraryFolderRoot) -> Unit = {},
    title: String = "Choose Destination Folder",
    actionVerb: String = "File",
    showNormalizeToggle: Boolean = true,
    onDismiss: () -> Unit,
    onConfirm: (targetLibraryId: Int, targetFolder: String, normalizeFilenames: Boolean) -> Unit,
) {
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    var libraryRoot by remember { mutableStateOf(cachedRoot) }
    var loadingTree by remember { mutableStateOf(cachedRoot == null) }
    var searchQuery by remember { mutableStateOf("") }
    var remoteSearchHits by remember { mutableStateOf<List<FlatFolderEntry>?>(null) }
    var usedSemanticSearch by remember { mutableStateOf(false) }
    var searchingRemote by remember { mutableStateOf(false) }
    var browsePath by remember { mutableStateOf("") }
    var selectedLibraryId by remember { mutableStateOf(targetLibraryId) }
    var selectedFolder by remember { mutableStateOf(initialSuggestion?.suggestedFolder ?: "") }
    var creatingNew by remember { mutableStateOf(false) }
    var newFolderName by remember { mutableStateOf("") }
    var normalizeFilenames by remember { mutableStateOf(false) }

    LaunchedEffect(targetLibraryId) {
        if (libraryRoot != null && libraryRoot?.libraryId == targetLibraryId) {
            loadingTree = false
            return@LaunchedEffect
        }
        loadingTree = true
        try {
            val tree = api.getFolderTree()
            val matched = tree.libraries.firstOrNull { it.libraryId == targetLibraryId }
                ?: tree.libraries.firstOrNull()
            if (matched != null) {
                libraryRoot = matched
                selectedLibraryId = matched.libraryId
                onLoadedRoot(matched)
            }
        } catch (_: Exception) {
        } finally {
            loadingTree = false
        }
    }

    // Semantic + fuzzy server folder search (`GET /api/folders/search?q=...`) with 250ms debounce
    LaunchedEffect(searchQuery, targetLibraryId) {
        val trimmed = searchQuery.trim()
        if (trimmed.isEmpty()) {
            remoteSearchHits = null
            usedSemanticSearch = false
            searchingRemote = false
            return@LaunchedEffect
        }
        searchingRemote = true
        delay(250L)
        try {
            val res = api.searchFolders(
                query = trimmed,
                libraryId = targetLibraryId,
                limit = 60,
            )
            remoteSearchHits = res.items.map { it.toFlatEntry() }
            usedSemanticSearch = res.usedSemantic
        } catch (_: Exception) {
            // Gracefully fall back to local flattened folder tree search if offline
            remoteSearchHits = null
            usedSemanticSearch = false
        } finally {
            searchingRemote = false
        }
    }

    val allFlatFolders = remember(libraryRoot) {
        val list = mutableListOf<FlatFolderEntry>()
        libraryRoot?.let {
            flattenFolderNodes(it.libraryId, it.libraryName, it.children, list)
        }
        list
    }

    val currentChildren = remember(libraryRoot, browsePath) {
        findChildrenAtPath(libraryRoot, browsePath)
    }

    val searchResults = remember(allFlatFolders, searchQuery, remoteSearchHits) {
        val q = searchQuery.trim().lowercase()
        if (q.isEmpty()) {
            emptyList()
        } else {
            remoteSearchHits ?: allFlatFolders.filter { it.path.lowercase().contains(q) }.take(60)
        }
    }

    val suggestedOptions = remember(initialSuggestion) {
        buildList {
            if (initialSuggestion != null) {
                add(initialSuggestion.suggestedFolder to initialSuggestion.reason)
                initialSuggestion.alternatives.forEach { alt ->
                    if (alt.folder != initialSuggestion.suggestedFolder) {
                        add(alt.folder to alt.reason)
                    }
                }
            }
        }
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
        containerColor = MirrormereColors.BgElevated,
    ) {
        Column(
            verticalArrangement = Arrangement.spacedBy(10.dp),
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 6.dp)
                .padding(bottom = 24.dp),
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text(
                        text = title,
                        color = MirrormereColors.Fg,
                        fontSize = 17.sp,
                        fontWeight = FontWeight.Bold,
                    )
                    Text(
                        text = "$actionVerb $itemCount ${if (itemCount == 1) "item" else "items"} into ${libraryRoot?.libraryName ?: "Main Library"}",
                        color = MirrormereColors.FgMuted,
                        fontSize = 12.sp,
                    )
                }
                IconButton(onClick = onDismiss) {
                    Icon(Icons.Filled.Close, "Close", tint = MirrormereColors.FgMuted)
                }
            }

            // AI Suggestions & Alternatives (1-tap quick picks)
            if (suggestedOptions.isNotEmpty()) {
                Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                        Icon(Icons.Filled.AutoAwesome, null, tint = MirrormereColors.Warning, modifier = Modifier.size(14.dp))
                        Text("AI Suggestions", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = MirrormereColors.FgMuted)
                    }
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        suggestedOptions.forEach { (folder, _) ->
                            FilterChip(
                                selected = selectedFolder == folder,
                                onClick = {
                                    selectedFolder = folder
                                    selectedLibraryId = targetLibraryId
                                },
                                label = { Text(folder, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                            )
                        }
                    }
                }
            }

            // Semantic + Fuzzy Search across all folders
            OutlinedTextField(
                value = searchQuery,
                onValueChange = { searchQuery = it },
                singleLine = true,
                leadingIcon = { Icon(Icons.Filled.Search, null, tint = MirrormereColors.FgMuted) },
                trailingIcon = {
                    if (searchingRemote) {
                        CircularProgressIndicator(
                            modifier = Modifier.size(18.dp),
                            strokeWidth = 2.dp,
                            color = MirrormereColors.Accent,
                        )
                    } else if (searchQuery.isNotEmpty()) {
                        IconButton(onClick = { searchQuery = "" }) {
                            Icon(Icons.Filled.Close, "Clear search", tint = MirrormereColors.FgMuted)
                        }
                    }
                },
                placeholder = { Text("Search folders (fuzzy & AI semantic…)", fontSize = 13.sp) },
                modifier = Modifier.fillMaxWidth(),
            )

            // Breadcrumb & Create New Folder Bar (when browsing tree)
            if (searchQuery.isBlank()) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.weight(1f),
                    ) {
                        if (browsePath.isNotEmpty()) {
                            IconButton(
                                onClick = {
                                    browsePath = browsePath.substringBeforeLast('/', "")
                                },
                                modifier = Modifier.size(32.dp),
                            ) {
                                Icon(Icons.AutoMirrored.Filled.ArrowBack, "Up folder", tint = MirrormereColors.Accent)
                            }
                        }
                        Text(
                            text = if (browsePath.isBlank()) "Library Root" else browsePath,
                            color = MirrormereColors.Accent,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.clickable {
                                if (browsePath.isNotBlank()) {
                                    selectedFolder = browsePath
                                    selectedLibraryId = targetLibraryId
                                }
                            },
                        )
                    }
                    OutlinedButton(
                        onClick = { creatingNew = !creatingNew },
                    ) {
                        Icon(Icons.Filled.CreateNewFolder, null, Modifier.size(16.dp))
                        Spacer(Modifier.size(5.dp))
                        Text("New Folder", fontSize = 12.sp)
                    }
                }
            }

            // Create New Subfolder inline form
            if (creatingNew) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(MirrormereColors.Bg)
                        .border(1.dp, MirrormereColors.Accent.copy(alpha = 0.45f), RoundedCornerShape(10.dp))
                        .padding(10.dp),
                ) {
                    OutlinedTextField(
                        value = newFolderName,
                        onValueChange = { newFolderName = it },
                        singleLine = true,
                        label = {
                            Text(
                                if (browsePath.isBlank()) "New folder path" else "New folder inside $browsePath",
                                fontSize = 11.sp,
                            )
                        },
                        placeholder = { Text("e.g. 2026-12-26 Family Dinner", fontSize = 12.sp) },
                        modifier = Modifier.weight(1f),
                    )
                    Button(
                        enabled = newFolderName.trim().isNotEmpty(),
                        onClick = {
                            val clean = newFolderName.trim().trim('/')
                            if (clean.isNotEmpty()) {
                                selectedFolder = if (browsePath.isBlank()) clean else "$browsePath/$clean"
                                selectedLibraryId = targetLibraryId
                                newFolderName = ""
                                creatingNew = false
                            }
                        },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = MirrormereColors.Accent,
                            contentColor = Color(0xFF11121A),
                        ),
                    ) {
                        Text("Use", fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                    }
                }
            }

            // Folder Browser / Semantic Search Results List
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 160.dp, max = 280.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .background(MirrormereColors.Bg)
                    .border(1.dp, MirrormereColors.Border, RoundedCornerShape(10.dp)),
            ) {
                if (loadingTree) {
                    Box(Modifier.fillMaxWidth().height(160.dp), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator(color = MirrormereColors.Accent, modifier = Modifier.size(28.dp))
                    }
                } else if (searchQuery.isNotBlank()) {
                    if (searchResults.isEmpty() && !searchingRemote) {
                        Column(
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.Center,
                            modifier = Modifier.fillMaxWidth().height(160.dp).padding(16.dp),
                        ) {
                            Text("No existing folders match \"$searchQuery\"", color = MirrormereColors.FgMuted, fontSize = 13.sp)
                            Spacer(Modifier.height(8.dp))
                            OutlinedButton(onClick = {
                                selectedFolder = searchQuery.trim().trim('/')
                                selectedLibraryId = targetLibraryId
                                searchQuery = ""
                            }) {
                                Icon(Icons.Filled.CreateNewFolder, null, Modifier.size(16.dp))
                                Spacer(Modifier.size(5.dp))
                                Text("Create \"${searchQuery.trim()}\"", fontSize = 12.sp)
                            }
                        }
                    } else {
                        LazyColumn {
                            if (usedSemanticSearch) {
                                item(key = "__semantic_banner__") {
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .background(MirrormereColors.Accent.copy(alpha = 0.08f))
                                            .padding(horizontal = 12.dp, vertical = 5.dp),
                                    ) {
                                        Icon(
                                            Icons.Filled.AutoAwesome,
                                            null,
                                            tint = MirrormereColors.Accent,
                                            modifier = Modifier.size(13.dp),
                                        )
                                        Text(
                                            "Ranked with fuzzy + AI semantic folder search",
                                            color = MirrormereColors.Accent,
                                            fontSize = 11.sp,
                                        )
                                    }
                                }
                            }
                            items(searchResults, key = { "${it.libraryId}:${it.path}" }) { entry ->
                                val isSelected = selectedFolder == entry.path && selectedLibraryId == entry.libraryId
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .background(if (isSelected) MirrormereColors.Accent.copy(alpha = 0.14f) else Color.Transparent)
                                        .clickable {
                                            selectedFolder = entry.path
                                            selectedLibraryId = entry.libraryId
                                        }
                                        .padding(horizontal = 12.dp, vertical = 10.dp),
                                ) {
                                    Icon(
                                        Icons.Filled.Folder,
                                        null,
                                        tint = if (isSelected) MirrormereColors.Accent else MirrormereColors.Warning,
                                        modifier = Modifier.size(18.dp),
                                    )
                                    Spacer(Modifier.size(10.dp))
                                    Column(modifier = Modifier.weight(1f)) {
                                        Text(
                                            text = entry.path.ifBlank { entry.libraryName.ifBlank { "Library Root" } },
                                            color = MirrormereColors.Fg,
                                            fontSize = 13.sp,
                                            fontWeight = if (isSelected) FontWeight.SemiBold else FontWeight.Normal,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        Row(
                                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                                            verticalAlignment = Alignment.CenterVertically,
                                        ) {
                                            Text("%,d items".format(entry.totalCount), color = MirrormereColors.FgMuted, fontSize = 11.sp)
                                            entry.matchReason?.let { reason ->
                                                val badgeColor = when (reason) {
                                                    "semantic" -> MirrormereColors.Accent
                                                    "exact" -> MirrormereColors.Success
                                                    else -> MirrormereColors.FgMuted
                                                }
                                                Text(
                                                    text = if (reason == "semantic") "AI semantic" else reason,
                                                    color = badgeColor,
                                                    fontSize = 10.sp,
                                                    fontWeight = FontWeight.Medium,
                                                )
                                            }
                                        }
                                    }
                                    if (isSelected) {
                                        Icon(Icons.Filled.Check, "Selected", tint = MirrormereColors.Accent, modifier = Modifier.size(18.dp))
                                    }
                                }
                                HorizontalDivider(color = MirrormereColors.Border.copy(alpha = 0.5f))
                            }
                        }
                    }
                } else {
                    LazyColumn {
                        if (browsePath.isNotBlank()) {
                            item(key = "__use_current__") {
                                val isSelected = selectedFolder == browsePath
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .background(if (isSelected) MirrormereColors.Accent.copy(alpha = 0.14f) else MirrormereColors.BgElevated.copy(alpha = 0.4f))
                                        .clickable {
                                            selectedFolder = browsePath
                                            selectedLibraryId = targetLibraryId
                                        }
                                        .padding(horizontal = 12.dp, vertical = 10.dp),
                                ) {
                                    Icon(Icons.Filled.Check, null, tint = MirrormereColors.Accent, modifier = Modifier.size(16.dp))
                                    Spacer(Modifier.size(8.dp))
                                    Text(
                                        text = "Select this folder ($browsePath)",
                                        color = MirrormereColors.Accent,
                                        fontSize = 13.sp,
                                        fontWeight = FontWeight.SemiBold,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                HorizontalDivider(color = MirrormereColors.Border)
                            }
                        }
                        if (currentChildren.isEmpty()) {
                            item(key = "__empty__") {
                                Text(
                                    text = "No subfolders here. Select this folder above or tap New Folder.",
                                    color = MirrormereColors.FgMuted,
                                    fontSize = 12.sp,
                                    modifier = Modifier.padding(14.dp),
                                )
                            }
                        }
                        items(currentChildren, key = { it.path }) { node ->
                            val isSelected = selectedFolder == node.path
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .background(if (isSelected) MirrormereColors.Accent.copy(alpha = 0.14f) else Color.Transparent)
                                    .clickable {
                                        selectedFolder = node.path
                                        selectedLibraryId = targetLibraryId
                                    }
                                    .padding(start = 12.dp, end = 4.dp, top = 8.dp, bottom = 8.dp),
                            ) {
                                Icon(
                                    Icons.Filled.Folder,
                                    null,
                                    tint = if (isSelected) MirrormereColors.Accent else MirrormereColors.Warning,
                                    modifier = Modifier.size(19.dp),
                                )
                                Spacer(Modifier.size(10.dp))
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        text = node.name,
                                        color = MirrormereColors.Fg,
                                        fontSize = 13.sp,
                                        fontWeight = if (isSelected) FontWeight.SemiBold else FontWeight.Normal,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                    Text(
                                        text = "%,d items".format(node.totalCount) +
                                            if (node.children.isNotEmpty()) " · ${node.children.size} subfolders" else "",
                                        color = MirrormereColors.FgMuted,
                                        fontSize = 11.sp,
                                    )
                                }
                                if (isSelected) {
                                    Icon(Icons.Filled.Check, "Selected", tint = MirrormereColors.Accent, modifier = Modifier.size(18.dp))
                                }
                                if (node.children.isNotEmpty()) {
                                    IconButton(
                                        onClick = {
                                            browsePath = node.path
                                            selectedFolder = node.path
                                            selectedLibraryId = targetLibraryId
                                        },
                                    ) {
                                        Icon(Icons.Filled.ChevronRight, "Open subfolder", tint = MirrormereColors.FgMuted)
                                    }
                                }
                            }
                            HorizontalDivider(color = MirrormereColors.Border.copy(alpha = 0.5f))
                        }
                    }
                }
            }

            if (showNormalizeToggle) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.fillMaxWidth().clickable { normalizeFilenames = !normalizeFilenames },
                ) {
                    Checkbox(checked = normalizeFilenames, onCheckedChange = { normalizeFilenames = it })
                    Text("Normalize filenames on move", color = MirrormereColors.FgMuted, fontSize = 12.sp)
                }
            }

            Button(
                enabled = selectedFolder.trim().isNotEmpty(),
                onClick = {
                    val dest = selectedFolder.trim().trim('/')
                    if (dest.isNotEmpty()) {
                        onConfirm(selectedLibraryId, dest, normalizeFilenames)
                    }
                },
                colors = ButtonDefaults.buttonColors(
                    containerColor = MirrormereColors.Success,
                    contentColor = Color(0xFF11121A),
                ),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.AutoMirrored.Filled.DriveFileMove, null, Modifier.size(18.dp))
                Spacer(Modifier.size(6.dp))
                Text(
                    text = if (selectedFolder.isBlank()) {
                        "Select a folder above"
                    } else {
                        "$actionVerb $itemCount -> $selectedFolder"
                    },
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}
