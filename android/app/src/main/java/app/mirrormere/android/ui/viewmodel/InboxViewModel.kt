package app.mirrormere.android.ui.viewmodel

import android.content.ContentResolver
import android.net.Uri
import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import app.mirrormere.android.AssetMutationEvent
import app.mirrormere.android.MirrormereApp
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.BatchAssetPatchRequest
import app.mirrormere.android.data.model.CheckHashesRequest
import app.mirrormere.android.data.model.FileAssetsRequest
import app.mirrormere.android.data.model.FileItemRequest
import app.mirrormere.android.data.model.FolderSuggestionOut
import app.mirrormere.android.data.model.InboxEventGroup
import app.mirrormere.android.data.model.InboxIgnoreRequest
import app.mirrormere.android.data.model.LibraryFolderRoot
import app.mirrormere.android.data.model.SuggestFoldersRequest
import app.mirrormere.android.data.model.TrashAssetsRequest
import app.mirrormere.android.sync.MediaUploadHelper
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Pure helper merging paginated [InboxEventGroup] pages so groups split across
 * offset boundaries coalesce cleanly without duplicates.
 */
fun mergeInboxGroups(
    existing: List<InboxEventGroup>,
    incoming: List<InboxEventGroup>,
): List<InboxEventGroup> {
    if (existing.isEmpty()) return incoming
    if (incoming.isEmpty()) return existing
    val byId = LinkedHashMap<String, InboxEventGroup>(existing.size + incoming.size)
    for (g in existing) {
        byId[g.groupId] = g
    }
    for (g in incoming) {
        val prev = byId[g.groupId]
        if (prev == null) {
            byId[g.groupId] = g
        } else {
            val seen = prev.items.mapTo(HashSet()) { it.asset.id }
            val mergedItems = prev.items + g.items.filter { it.asset.id !in seen }
            byId[g.groupId] = prev.copy(
                items = mergedItems,
                itemCount = maxOf(prev.itemCount, g.itemCount, mergedItems.size),
            )
        }
    }
    return byId.values.toList()
}

class InboxViewModel(
    private val savedStateHandle: SavedStateHandle,
    private val app: MirrormereApp,
) : ViewModel() {

    val showIgnored: StateFlow<Boolean> = savedStateHandle.getStateFlow(KEY_SHOW_IGNORED, false)
    val openGroupId: StateFlow<String?> = savedStateHandle.getStateFlow<String?>(KEY_OPEN_GROUP_ID, null)
    val immediateTrashEnabled: StateFlow<Boolean> = savedStateHandle.getStateFlow(
        KEY_IMMEDIATE_TRASH,
        app.prefs.inboxImmediateTrashEnabled,
    )

    private val _groups = MutableStateFlow<List<InboxEventGroup>>(emptyList())
    val groups: StateFlow<List<InboxEventGroup>> = _groups.asStateFlow()

    private val _totalItems = MutableStateFlow(0)
    val totalItems: StateFlow<Int> = _totalItems.asStateFlow()

    private val _ignoredCount = MutableStateFlow(0)
    val ignoredCount: StateFlow<Int> = _ignoredCount.asStateFlow()

    private val _hasMore = MutableStateFlow(false)
    val hasMore: StateFlow<Boolean> = _hasMore.asStateFlow()
    private var nextOffset: Int = 0

    private val _loading = MutableStateFlow(true)
    val loading: StateFlow<Boolean> = _loading.asStateFlow()

    private val _loadingMore = MutableStateFlow(false)
    val loadingMore: StateFlow<Boolean> = _loadingMore.asStateFlow()

    private val _uploadingText = MutableStateFlow<String?>(null)
    val uploadingText: StateFlow<String?> = _uploadingText.asStateFlow()

    private val _targetLibId = MutableStateFlow<Int?>(null)
    val targetLibId: StateFlow<Int?> = _targetLibId.asStateFlow()

    private val _cachedFolderRoot = MutableStateFlow<LibraryFolderRoot?>(null)
    val cachedFolderRoot: StateFlow<LibraryFolderRoot?> = _cachedFolderRoot.asStateFlow()

    private val _suggestionsByAsset = MutableStateFlow<Map<Long, FolderSuggestionOut>>(emptyMap())
    val suggestionsByAsset: StateFlow<Map<Long, FolderSuggestionOut>> = _suggestionsByAsset.asStateFlow()

    private val _suggesting = MutableStateFlow(false)
    val suggesting: StateFlow<Boolean> = _suggesting.asStateFlow()

    private val _selectedIds = MutableStateFlow<Set<Long>>(emptySet())
    val selectedIds: StateFlow<Set<Long>> = _selectedIds.asStateFlow()

    /** Items staged for trash when Immediate Trash (skip staging) is OFF. */
    private val _stagedTrashIds = MutableStateFlow<Set<Long>>(emptySet())
    val stagedTrashIds: StateFlow<Set<Long>> = _stagedTrashIds.asStateFlow()

    private val _busyAction = MutableStateFlow(false)
    val busyAction: StateFlow<Boolean> = _busyAction.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error: StateFlow<String?> = _error.asStateFlow()

    init {
        refreshInbox()
    }

    fun setImmediateTrashEnabled(enabled: Boolean) {
        savedStateHandle[KEY_IMMEDIATE_TRASH] = enabled
        app.prefs.inboxImmediateTrashEnabled = enabled
        if (enabled) {
            _stagedTrashIds.value = emptySet()
        }
    }

    fun toggleShowIgnored() {
        val next = !showIgnored.value
        savedStateHandle[KEY_SHOW_IGNORED] = next
        savedStateHandle[KEY_OPEN_GROUP_ID] = null
        _selectedIds.value = emptySet()
        _stagedTrashIds.value = emptySet()
        refreshInbox(next)
    }

    fun openGroup(groupId: String, initialSelection: Set<Long>) {
        savedStateHandle[KEY_OPEN_GROUP_ID] = groupId
        _selectedIds.value = initialSelection
    }

    fun closeGroup() {
        savedStateHandle[KEY_OPEN_GROUP_ID] = null
        _selectedIds.value = emptySet()
    }

    fun toggleSelection(assetId: Long) {
        _selectedIds.value = if (assetId in _selectedIds.value) {
            _selectedIds.value - assetId
        } else {
            _selectedIds.value + assetId
        }
    }

    fun setSelection(ids: Set<Long>) {
        _selectedIds.value = ids
    }

    fun stageForTrash(assetIds: List<Long>) {
        _stagedTrashIds.value = _stagedTrashIds.value + assetIds.toSet()
        _selectedIds.value = _selectedIds.value - assetIds.toSet()
    }

    fun unstageFromTrash(assetIds: List<Long>) {
        _stagedTrashIds.value = _stagedTrashIds.value - assetIds.toSet()
    }

    fun clearStagedTrash() {
        _stagedTrashIds.value = emptySet()
    }

    fun updateCachedFolderRoot(root: LibraryFolderRoot) {
        _cachedFolderRoot.value = root
    }

    fun refreshInbox(showIgnoredOverride: Boolean = showIgnored.value) {
        viewModelScope.launch {
            _loading.value = true
            _error.value = null
            try {
                val overview = app.getApi().getInboxOverview(
                    limit = PAGE_SIZE,
                    offset = 0,
                    showIgnored = showIgnoredOverride,
                )
                _totalItems.value = overview.totalItems
                _ignoredCount.value = overview.ignoredCount
                _groups.value = overview.groups
                _hasMore.value = overview.hasMore
                nextOffset = overview.nextOffset ?: overview.groups.sumOf { it.items.size }
                if (_targetLibId.value == null && overview.mainLibraries.isNotEmpty()) {
                    _targetLibId.value = overview.mainLibraries.first().id
                }
                reconcileSelectionAndOpenGroup(overview.groups)
            } catch (e: Exception) {
                _error.value = ApiClientFactory.friendlyError(e)
            } finally {
                _loading.value = false
            }
        }
    }

    fun loadMoreInbox() {
        if (!_hasMore.value || _loadingMore.value || _loading.value) return
        viewModelScope.launch {
            _loadingMore.value = true
            try {
                val overview = app.getApi().getInboxOverview(
                    limit = PAGE_SIZE,
                    offset = nextOffset,
                    showIgnored = showIgnored.value,
                )
                val merged = mergeInboxGroups(_groups.value, overview.groups)
                _groups.value = merged
                _totalItems.value = overview.totalItems
                _ignoredCount.value = overview.ignoredCount
                val pageItemCount = overview.groups.sumOf { it.items.size }
                _hasMore.value = overview.hasMore && pageItemCount > 0
                nextOffset = overview.nextOffset ?: (nextOffset + pageItemCount)
            } catch (_: Exception) {
            } finally {
                _loadingMore.value = false
            }
        }
    }

    private fun reconcileSelectionAndOpenGroup(loadedGroups: List<InboxEventGroup>) {
        val allValidIds = loadedGroups.flatMap { g -> g.items.map { it.asset.id } }.toSet()
        _stagedTrashIds.value = _stagedTrashIds.value.intersect(allValidIds)
        val openId = openGroupId.value
        val currentOpen = loadedGroups.firstOrNull { it.groupId == openId }
        if (openId != null && currentOpen == null) {
            savedStateHandle[KEY_OPEN_GROUP_ID] = null
            _selectedIds.value = emptySet()
        } else if (currentOpen != null) {
            val validIds = currentOpen.items.map { it.asset.id }.toSet()
            _selectedIds.value = _selectedIds.value.intersect(validIds)
        }
    }

    fun suggestFoldersForLoadedGroups(onToast: (String) -> Unit) {
        if (_suggesting.value) return
        val allIds = _groups.value.flatMap { g -> g.items.map { it.asset.id } }
        if (allIds.isEmpty()) return
        viewModelScope.launch {
            _suggesting.value = true
            try {
                val merged = LinkedHashMap<Long, FolderSuggestionOut>(_suggestionsByAsset.value)
                var totalSuggested = 0
                for (chunk in allIds.chunked(120)) {
                    val res = app.getApi().suggestInboxFolders(SuggestFoldersRequest(chunk))
                    _targetLibId.value = res.targetLibraryId
                    res.suggestions.forEach { s ->
                        merged[s.assetId] = s
                        totalSuggested += 1
                    }
                }
                _suggestionsByAsset.value = merged
                onToast("Suggested folders for $totalSuggested items!")
            } catch (e: Exception) {
                onToast("Suggest failed: ${ApiClientFactory.friendlyError(e)}")
            } finally {
                _suggesting.value = false
            }
        }
    }

    fun ensureTargetLibraryId(onResolved: (Int?) -> Unit) {
        val existing = _targetLibId.value
        if (existing != null) {
            onResolved(existing)
            return
        }
        viewModelScope.launch {
            try {
                val tree = app.getApi().getFolderTree()
                val first = tree.libraries.firstOrNull()
                if (first != null) {
                    _targetLibId.value = first.libraryId
                    _cachedFolderRoot.value = first
                }
                onResolved(_targetLibId.value)
            } catch (_: Exception) {
                onResolved(null)
            }
        }
    }

    fun ignoreOrRestoreAssets(
        assetIds: List<Long>,
        restore: Boolean,
        onToast: (String) -> Unit,
    ) {
        if (assetIds.isEmpty()) return
        viewModelScope.launch {
            _busyAction.value = true
            try {
                val req = InboxIgnoreRequest(assetIds = assetIds)
                val res = if (restore) {
                    app.getApi().unignoreInboxAssets(req)
                } else {
                    app.getApi().ignoreInboxAssets(req)
                }
                _ignoredCount.value = res.ignoredCount
                _selectedIds.value = _selectedIds.value - assetIds.toSet()
                _stagedTrashIds.value = _stagedTrashIds.value - assetIds.toSet()
                onToast(
                    if (restore) {
                        "Restored ${res.count} ${if (res.count == 1) "item" else "items"} to Inbox"
                    } else {
                        "Ignored ${res.count} ${if (res.count == 1) "item" else "items"}"
                    },
                )
                refreshInbox(showIgnored.value)
            } catch (e: Exception) {
                onToast("${if (restore) "Restore" else "Ignore"} failed: ${ApiClientFactory.friendlyError(e)}")
            } finally {
                _busyAction.value = false
            }
        }
    }

    fun fileAssetsToFolder(
        assetIds: List<Long>,
        libraryId: Int,
        folder: String,
        normalizeFilenames: Boolean,
        onDone: (String) -> Unit,
    ) {
        if (assetIds.isEmpty()) return
        viewModelScope.launch {
            _busyAction.value = true
            try {
                val fileItems = assetIds.map { id ->
                    FileItemRequest(
                        assetId = id,
                        targetLibraryId = libraryId,
                        targetFolder = folder,
                    )
                }
                val res = app.getApi().fileInboxAssets(
                    FileAssetsRequest(items = fileItems, normalizeFilenames = normalizeFilenames),
                )
                _selectedIds.value = _selectedIds.value - assetIds.toSet()
                _stagedTrashIds.value = _stagedTrashIds.value - assetIds.toSet()
                _cachedFolderRoot.value = null
                onDone("Filed ${res.movedCount} ${if (res.movedCount == 1) "photo" else "photos"} -> $folder")
                refreshInbox()
            } catch (e: Exception) {
                onDone("Filing failed: ${ApiClientFactory.friendlyError(e)}")
            } finally {
                _busyAction.value = false
            }
        }
    }

    fun trashAssets(
        assetIds: List<Long>,
        immediateLabel: Boolean = false,
        onDone: (String) -> Unit,
    ) {
        if (assetIds.isEmpty()) return
        viewModelScope.launch {
            _busyAction.value = true
            try {
                val res = app.getApi().trashInboxAssets(TrashAssetsRequest(assetIds = assetIds, confirm = true))
                _selectedIds.value = _selectedIds.value - assetIds.toSet()
                _stagedTrashIds.value = _stagedTrashIds.value - assetIds.toSet()
                app.getDatabase().assetDao().deleteByAssetIds(assetIds)
                app.emitAssetMutation(AssetMutationEvent.Deleted(assetIds))
                val suffix = if (immediateLabel) " immediately" else ""
                onDone(
                    "Moved ${res.trashedCount} ${if (res.trashedCount == 1) "item" else "items"} to Trash$suffix",
                )
                refreshInbox()
            } catch (e: Exception) {
                onDone("Trash failed: ${ApiClientFactory.friendlyError(e)}")
            } finally {
                _busyAction.value = false
            }
        }
    }

    fun batchRateSelected(
        stars: Int,
        onDone: (String) -> Unit,
    ) {
        val activeIds = _selectedIds.value.toList()
        if (activeIds.isEmpty()) return
        viewModelScope.launch {
            _busyAction.value = true
            try {
                val res = app.getApi().batchPatchAssets(
                    BatchAssetPatchRequest(assetIds = activeIds, rating = stars),
                )
                val updated = res.updatedIds.ifEmpty { activeIds }
                app.getDatabase().assetDao().updateRating(updated, stars)
                app.emitAssetMutation(AssetMutationEvent.Rated(updated, stars))
                onDone("Rated ${updated.size} photos $stars★")
                refreshInbox()
            } catch (e: Exception) {
                onDone("Rate failed: ${ApiClientFactory.friendlyError(e)}")
            } finally {
                _busyAction.value = false
            }
        }
    }

    fun uploadUris(
        resolver: ContentResolver,
        uris: List<Uri>,
        onToast: (String) -> Unit,
    ) {
        if (uris.isEmpty()) return
        viewModelScope.launch {
            var uploaded = 0
            var dupes = 0
            var failed = 0
            var firstError: String? = null

            val uniqueHashed = mutableListOf<Pair<Uri, String>>()
            val seenLocalHashes = HashSet<String>()
            uris.forEachIndexed { idx, uri ->
                _uploadingText.value = "Checking ${idx + 1} of ${uris.size}…"
                try {
                    val sha = withContext(Dispatchers.IO) {
                        MediaUploadHelper.computeSha256(resolver, uri)
                    }.lowercase()
                    if (seenLocalHashes.add(sha)) {
                        uniqueHashed.add(uri to sha)
                    } else {
                        dupes += 1
                    }
                } catch (e: Exception) {
                    failed += 1
                    if (firstError == null) firstError = ApiClientFactory.friendlyError(e)
                }
            }

            val existingOnServer = HashSet<String>()
            for (chunk in uniqueHashed.chunked(500)) {
                try {
                    val checkResp = app.getApi().checkHashes(CheckHashesRequest(chunk.map { it.second }))
                    checkResp.existing.forEach { existingOnServer.add(it.lowercase()) }
                } catch (e: Exception) {
                    _uploadingText.value = null
                    onToast("Upload check failed: ${ApiClientFactory.friendlyError(e)}")
                    return@launch
                }
            }

            val toUpload = uniqueHashed.filter { it.second !in existingOnServer }
            dupes += (uniqueHashed.size - toUpload.size)

            val sessionStore = app.getUploadSessionStore()
            toUpload.forEachIndexed { idx, (uri, sha) ->
                _uploadingText.value = "Uploading ${idx + 1} of ${toUpload.size}…"
                try {
                    val res = withContext(Dispatchers.IO) {
                        MediaUploadHelper.uploadUri(
                            resolver = resolver,
                            api = app.getApi(),
                            uri = uri,
                            precomputedSha256 = sha,
                            sessionStore = sessionStore,
                            onProgress = { sent, total ->
                                if (total > MediaUploadHelper.CHUNKED_UPLOAD_THRESHOLD_BYTES) {
                                    val pct = ((sent * 100L) / total).toInt().coerceIn(0, 100)
                                    _uploadingText.value = "Uploading ${idx + 1} of ${toUpload.size} ($pct%)…"
                                }
                            },
                        )
                    }
                    if (res.status == "duplicate") dupes += 1 else uploaded += 1
                } catch (e: Exception) {
                    failed += 1
                    if (firstError == null) firstError = ApiClientFactory.friendlyError(e)
                }
            }

            _uploadingText.value = null
            val msg = buildString {
                append("Uploaded $uploaded")
                if (dupes > 0) append(" ($dupes already backed up)")
                if (failed > 0) {
                    append(", $failed failed")
                    if (!firstError.isNullOrBlank()) append(": $firstError")
                }
            }
            onToast(msg)
            if (uploaded > 0) {
                refreshInbox()
            }
        }
    }

    companion object {
        private const val PAGE_SIZE = 120
        private const val KEY_SHOW_IGNORED = "inbox_show_ignored"
        private const val KEY_OPEN_GROUP_ID = "inbox_open_group_id"
        private const val KEY_IMMEDIATE_TRASH = "inbox_immediate_trash"

        fun factory(app: MirrormereApp): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(
                    modelClass: Class<T>,
                    extras: CreationExtras,
                ): T {
                    return InboxViewModel(extras.createSavedStateHandle(), app) as T
                }
            }
    }
}
