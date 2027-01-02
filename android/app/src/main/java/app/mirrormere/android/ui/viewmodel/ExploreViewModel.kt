package app.mirrormere.android.ui.viewmodel

import androidx.lifecycle.SavedStateHandle
import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.createSavedStateHandle
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import androidx.paging.Pager
import androidx.paging.PagingConfig
import androidx.paging.PagingData
import androidx.paging.cachedIn
import app.mirrormere.android.MirrormereApp
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.data.model.CollectionOut
import app.mirrormere.android.data.model.FolderNode
import app.mirrormere.android.data.model.FolderSearchHit
import app.mirrormere.android.data.model.GeoIgnoreRequest
import app.mirrormere.android.data.model.GeoTagRequest
import app.mirrormere.android.data.model.LibraryFolderRoot
import app.mirrormere.android.data.model.MapClusterOut
import app.mirrormere.android.data.model.MoveAssetsRequest
import app.mirrormere.android.data.model.MoveAssetsResponse
import app.mirrormere.android.data.model.OnThisDayYearGroup
import app.mirrormere.android.data.model.PersonSummary
import app.mirrormere.android.data.model.UntaggedGroup
import app.mirrormere.android.data.paging.CursorAssetPage
import app.mirrormere.android.data.paging.CursorAssetPagingSource
import app.mirrormere.android.data.paging.OffsetAssetPage
import app.mirrormere.android.data.paging.OffsetAssetPagingSource
import app.mirrormere.android.ui.components.MAP_VIEWPORT_DEBOUNCE_MS
import app.mirrormere.android.ui.components.MapViewport
import app.mirrormere.android.ui.components.MapViewportDebouncer
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.launch

enum class ExploreTab(val label: String) {
    PEOPLE("People"),
    MAP("Map"),
    NEEDS_GPS("Needs GPS"),
    FOLDERS("Folders"),
    COLLECTIONS("Albums"),
    MEMORIES("On This Day"),
}

data class FolderDrill(
    val libraryId: Int,
    val title: String,
    val path: String,
    val children: List<FolderNode>,
)

data class MapPhotoQuery(
    val label: String,
    val bboxParam: String,
)

@OptIn(ExperimentalCoroutinesApi::class)
class ExploreViewModel(
    private val savedStateHandle: SavedStateHandle,
    private val app: MirrormereApp,
) : ViewModel() {

    val tab: StateFlow<ExploreTab> = savedStateHandle
        .getStateFlow(KEY_TAB, ExploreTab.PEOPLE.name)
        .map { name -> ExploreTab.entries.firstOrNull { it.name == name } ?: ExploreTab.PEOPLE }
        .stateIn(viewModelScope, SharingStarted.Eagerly, ExploreTab.PEOPLE)

    private val _selectedPerson = MutableStateFlow<PersonSummary?>(null)
    val selectedPerson: StateFlow<PersonSummary?> = _selectedPerson.asStateFlow()

    private val _selectedCollection = MutableStateFlow<CollectionOut?>(null)
    val selectedCollection: StateFlow<CollectionOut?> = _selectedCollection.asStateFlow()

    private val _folderStack = MutableStateFlow<List<FolderDrill>>(emptyList())
    val folderStack: StateFlow<List<FolderDrill>> = _folderStack.asStateFlow()

    private val _selectedFolderAssetIds = MutableStateFlow<Set<Long>>(emptySet())
    val selectedFolderAssetIds: StateFlow<Set<Long>> = _selectedFolderAssetIds.asStateFlow()

    private val _mapClusterQuery = MutableStateFlow<MapPhotoQuery?>(null)
    val mapClusterQuery: StateFlow<MapPhotoQuery?> = _mapClusterQuery.asStateFlow()

    // Tab datasets
    private val _people = MutableStateFlow<List<PersonSummary>>(emptyList())
    val people: StateFlow<List<PersonSummary>> = _people.asStateFlow()

    private val _mapClusters = MutableStateFlow<List<MapClusterOut>>(emptyList())
    val mapClusters: StateFlow<List<MapClusterOut>> = _mapClusters.asStateFlow()

    private val _totalGeotagged = MutableStateFlow(0)
    val totalGeotagged: StateFlow<Int> = _totalGeotagged.asStateFlow()

    private val _untaggedGroups = MutableStateFlow<List<UntaggedGroup>>(emptyList())
    val untaggedGroups: StateFlow<List<UntaggedGroup>> = _untaggedGroups.asStateFlow()

    private val _totalUntagged = MutableStateFlow(0)
    val totalUntagged: StateFlow<Int> = _totalUntagged.asStateFlow()

    private val _untaggedHasMore = MutableStateFlow(false)
    val untaggedHasMore: StateFlow<Boolean> = _untaggedHasMore.asStateFlow()

    private val _loadingMoreUntagged = MutableStateFlow(false)
    val loadingMoreUntagged: StateFlow<Boolean> = _loadingMoreUntagged.asStateFlow()
    private var untaggedNextOffset: Int = 0

    private val _folderRoots = MutableStateFlow<List<LibraryFolderRoot>>(emptyList())
    val folderRoots: StateFlow<List<LibraryFolderRoot>> = _folderRoots.asStateFlow()

    val folderSearchQuery: StateFlow<String> = savedStateHandle.getStateFlow(KEY_FOLDER_SEARCH, "")
    private val _folderSearchHits = MutableStateFlow<List<FolderSearchHit>>(emptyList())
    val folderSearchHits: StateFlow<List<FolderSearchHit>> = _folderSearchHits.asStateFlow()
    private val _folderSearchUsedSemantic = MutableStateFlow(false)
    val folderSearchUsedSemantic: StateFlow<Boolean> = _folderSearchUsedSemantic.asStateFlow()
    private val _searchingFolders = MutableStateFlow(false)
    val searchingFolders: StateFlow<Boolean> = _searchingFolders.asStateFlow()
    private var folderSearchJob: Job? = null

    private val _collections = MutableStateFlow<List<CollectionOut>>(emptyList())
    val collections: StateFlow<List<CollectionOut>> = _collections.asStateFlow()

    private val _memories = MutableStateFlow<List<OnThisDayYearGroup>>(emptyList())
    val memories: StateFlow<List<OnThisDayYearGroup>> = _memories.asStateFlow()

    private val _loading = MutableStateFlow(true)
    val loading: StateFlow<Boolean> = _loading.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error: StateFlow<String?> = _error.asStateFlow()

    private val loadedTabs = mutableSetOf<ExploreTab>()
    private val folderRefreshNonce = MutableStateFlow(0L)

    // Debounced map viewport fetcher that cancels any in-flight request immediately on pan/zoom
    private val mapDebouncer = MapViewportDebouncer(
        scope = viewModelScope,
        debounceMs = MAP_VIEWPORT_DEBOUNCE_MS,
    ) { vp ->
        try {
            val res = app.getApi().getMapClusters(vp.minLat, vp.maxLat, vp.minLon, vp.maxLon, vp.zoom)
            _mapClusters.value = res.clusters
            _totalGeotagged.value = res.totalGeotagged
        } catch (ce: CancellationException) {
            throw ce
        } catch (_: Exception) {
        }
    }

    // Infinite Paging 3 flows for all Explore drill-downs (zero 90/120 truncation caps!)
    val personPagedAssets: Flow<PagingData<AssetSummary>> = _selectedPerson
        .flatMapLatest { person ->
            if (person == null) {
                flowOf(PagingData.empty())
            } else {
                Pager(
                    config = PagingConfig(pageSize = 120, prefetchDistance = 36, initialLoadSize = 120, enablePlaceholders = false),
                    pagingSourceFactory = {
                        CursorAssetPagingSource(
                            fetchPage = { cursor, limit ->
                                val res = app.getApi().getPersonAssets(person.id, limit = limit, cursor = cursor)
                                CursorAssetPage(res.items, res.nextCursor, res.totalCount)
                            },
                        )
                    },
                ).flow
            }
        }
        .cachedIn(viewModelScope)

    val collectionPagedAssets: Flow<PagingData<AssetSummary>> = _selectedCollection
        .flatMapLatest { col ->
            if (col == null) {
                flowOf(PagingData.empty())
            } else {
                Pager(
                    config = PagingConfig(pageSize = 120, prefetchDistance = 36, initialLoadSize = 120, enablePlaceholders = false),
                    pagingSourceFactory = {
                        CursorAssetPagingSource(
                            fetchPage = { cursor, limit ->
                                val res = app.getApi().getCollectionAssets(col.id, limit = limit, cursor = cursor)
                                CursorAssetPage(res.items, res.nextCursor, res.totalCount)
                            },
                        )
                    },
                ).flow
            }
        }
        .cachedIn(viewModelScope)

    val folderPagedAssets: Flow<PagingData<AssetSummary>> = combine(_folderStack, folderRefreshNonce) { stack, _ ->
        stack.lastOrNull()
    }
        .flatMapLatest { top ->
            if (top == null) {
                flowOf(PagingData.empty())
            } else {
                Pager(
                    config = PagingConfig(pageSize = 120, prefetchDistance = 36, initialLoadSize = 120, enablePlaceholders = false),
                    pagingSourceFactory = {
                        OffsetAssetPagingSource(
                            fetchPage = { offset, limit ->
                                val res = app.getApi().getFolderAssets(
                                    libraryId = top.libraryId,
                                    folderPath = top.path,
                                    includeSubfolders = false,
                                    limit = limit,
                                    offset = offset,
                                )
                                OffsetAssetPage(
                                    items = res.items,
                                    total = res.total,
                                    hasMore = res.hasMore,
                                    nextOffset = res.nextOffset,
                                )
                            },
                        )
                    },
                ).flow
            }
        }
        .cachedIn(viewModelScope)

    val mapClusterPagedAssets: Flow<PagingData<AssetSummary>> = _mapClusterQuery
        .flatMapLatest { query ->
            if (query == null) {
                flowOf(PagingData.empty())
            } else {
                Pager(
                    config = PagingConfig(pageSize = 120, prefetchDistance = 36, initialLoadSize = 120, enablePlaceholders = false),
                    pagingSourceFactory = {
                        CursorAssetPagingSource(
                            fetchPage = { cursor, limit ->
                                val res = app.getApi().search(
                                    bbox = query.bboxParam,
                                    limit = limit,
                                    cursor = cursor,
                                )
                                CursorAssetPage(res.items, res.nextCursor, res.totalCount, res.queryMs)
                            },
                        )
                    },
                ).flow
            }
        }
        .cachedIn(viewModelScope)

    init {
        loadTab(tab.value, force = false)
    }

    fun selectTab(next: ExploreTab) {
        savedStateHandle[KEY_TAB] = next.name
        loadTab(next, force = false)
    }

    fun loadTab(target: ExploreTab, force: Boolean = true) {
        if (!force && target in loadedTabs) {
            _loading.value = false
            return
        }
        viewModelScope.launch {
            _error.value = null
            _loading.value = true
            try {
                when (target) {
                    ExploreTab.PEOPLE -> _people.value = app.getApi().getPeopleOverview().people
                    ExploreTab.MAP -> {
                        val res = app.getApi().getMapClusters(20.0, 55.0, -130.0, -60.0, 4)
                        _mapClusters.value = res.clusters
                        _totalGeotagged.value = res.totalGeotagged
                    }
                    ExploreTab.NEEDS_GPS -> {
                        val res = app.getApi().getUntaggedGroups(limit = 40, offset = 0, showIgnored = false)
                        _untaggedGroups.value = res.groups
                        _totalUntagged.value = res.totalUntaggedAssets
                        _untaggedHasMore.value = res.hasMore
                        untaggedNextOffset = res.nextOffset ?: res.groups.size
                    }
                    ExploreTab.FOLDERS -> {
                        _folderRoots.value = app.getApi().getFolderTree().libraries
                    }
                    ExploreTab.COLLECTIONS -> {
                        _collections.value = app.getApi().getCollections().items
                    }
                    ExploreTab.MEMORIES -> {
                        _memories.value = app.getApi().getOnThisDay().groups
                    }
                }
                loadedTabs.add(target)
            } catch (e: Exception) {
                _error.value = ApiClientFactory.friendlyError(e)
            } finally {
                _loading.value = false
            }
        }
    }

    fun loadMoreUntaggedGroups() {
        if (!_untaggedHasMore.value || _loadingMoreUntagged.value) return
        viewModelScope.launch {
            _loadingMoreUntagged.value = true
            try {
                val res = app.getApi().getUntaggedGroups(
                    limit = 40,
                    offset = untaggedNextOffset,
                    showIgnored = false,
                )
                val existingKeys = _untaggedGroups.value.map { it.groupKey }.toHashSet()
                _untaggedGroups.value = _untaggedGroups.value + res.groups.filter { it.groupKey !in existingKeys }
                _totalUntagged.value = res.totalUntaggedAssets
                _untaggedHasMore.value = res.hasMore && res.groups.isNotEmpty()
                untaggedNextOffset = res.nextOffset ?: (untaggedNextOffset + res.groups.size)
            } catch (_: Exception) {
            } finally {
                _loadingMoreUntagged.value = false
            }
        }
    }

    fun onMapViewportChanged(viewport: MapViewport) {
        mapDebouncer.submit(viewport)
    }

    fun openMapPin(
        cluster: MapClusterOut,
        onOpenSingleAsset: (AssetSummary) -> Unit,
    ) {
        // Single photo pin: fetch detail and jump straight to Loupe!
        val singleAssetId = cluster.assetId
        if (!cluster.isCluster && cluster.count <= 1 && singleAssetId != null) {
            viewModelScope.launch {
                try {
                    val d = app.getApi().getAssetDetail(singleAssetId)
                    onOpenSingleAsset(
                        AssetSummary(
                            id = d.id,
                            libraryId = d.libraryId,
                            relPath = d.relPath,
                            filename = d.filename,
                            mediaType = d.mediaType,
                            width = d.width,
                            height = d.height,
                            capturedAt = d.capturedAt,
                            rating = d.rating,
                            flag = d.flag,
                            hasLivePhoto = d.hasLivePhoto,
                            hasRawPair = d.hasRawPair,
                            locationShort = d.locationShort,
                            microUrl = d.microUrl,
                            gridUrl = d.gridUrl,
                            editProxyRev = d.editProxyRev,
                            videoProxyUrl = d.videoProxyUrl,
                            hasMotionPhoto = d.hasMotionPhoto,
                            motionVideoUrl = d.motionVideoUrl,
                        ),
                    )
                } catch (_: Exception) {
                    openMapBboxGrid(cluster)
                }
            }
            return
        }
        openMapBboxGrid(cluster)
    }

    private fun openMapBboxGrid(cluster: MapClusterOut) {
        // Backend `map_ocr.py` returns bbox as [min_lat, max_lat, min_lon, max_lon], matching `assets.py` parse_bbox_param
        val bbox = if (cluster.bbox.size == 4) {
            val minLat = cluster.bbox[0]
            val maxLat = cluster.bbox[1]
            val minLon = cluster.bbox[2]
            val maxLon = cluster.bbox[3]
            val padLat = if (kotlin.math.abs(maxLat - minLat) < 1e-5) 0.0005 else 0.0
            val padLon = if (kotlin.math.abs(maxLon - minLon) < 1e-5) 0.0005 else 0.0
            listOf(
                (minLat - padLat).coerceIn(-90.0, 90.0),
                (maxLat + padLat).coerceIn(-90.0, 90.0),
                (minLon - padLon).coerceIn(-180.0, 180.0),
                (maxLon + padLon).coerceIn(-180.0, 180.0),
            ).joinToString(",")
        } else {
            val minLat = (cluster.lat - 0.001).coerceIn(-90.0, 90.0)
            val maxLat = (cluster.lat + 0.001).coerceIn(-90.0, 90.0)
            val minLon = (cluster.lon - 0.001).coerceIn(-180.0, 180.0)
            val maxLon = (cluster.lon + 0.001).coerceIn(-180.0, 180.0)
            "$minLat,$maxLat,$minLon,$maxLon"
        }
        _mapClusterQuery.value = MapPhotoQuery(
            label = cluster.placeLabel ?: "${cluster.count} Photos Here",
            bboxParam = bbox,
        )
    }

    fun selectPerson(person: PersonSummary?) {
        _selectedPerson.value = person
    }

    fun selectCollection(col: CollectionOut?) {
        _selectedCollection.value = col
    }

    fun pushFolder(drill: FolderDrill) {
        _selectedFolderAssetIds.value = emptySet()
        _folderStack.value = _folderStack.value + drill
    }

    fun openFolderFromSearchHit(hit: FolderSearchHit) {
        val matchingChildren = findFolderChildren(hit.libraryId, hit.folderPath)
        _selectedFolderAssetIds.value = emptySet()
        _folderStack.value = listOf(
            FolderDrill(
                libraryId = hit.libraryId,
                title = hit.leafName.ifBlank { hit.folderPath.substringAfterLast('/').ifBlank { hit.libraryName } },
                path = hit.folderPath,
                children = matchingChildren,
            ),
        )
    }

    private fun findFolderChildren(libraryId: Int, path: String): List<FolderNode> {
        val root = _folderRoots.value.firstOrNull { it.libraryId == libraryId } ?: return emptyList()
        if (path.isBlank()) return root.children
        fun walk(nodes: List<FolderNode>): List<FolderNode>? {
            for (n in nodes) {
                if (n.path == path) return n.children
                if (path.startsWith(n.path + "/")) return walk(n.children)
            }
            return null
        }
        return walk(root.children) ?: emptyList()
    }

    fun updateFolderSearchQuery(q: String) {
        savedStateHandle[KEY_FOLDER_SEARCH] = q
        folderSearchJob?.cancel()
        val trimmed = q.trim()
        if (trimmed.isEmpty()) {
            _folderSearchHits.value = emptyList()
            _folderSearchUsedSemantic.value = false
            _searchingFolders.value = false
            return
        }
        folderSearchJob = viewModelScope.launch {
            _searchingFolders.value = true
            delay(250L)
            try {
                val res = app.getApi().searchFolders(query = trimmed, limit = 60)
                _folderSearchHits.value = res.items
                _folderSearchUsedSemantic.value = res.usedSemantic
            } catch (ce: CancellationException) {
                throw ce
            } catch (_: Exception) {
                _folderSearchHits.value = emptyList()
                _folderSearchUsedSemantic.value = false
            } finally {
                _searchingFolders.value = false
            }
        }
    }

    fun toggleFolderAssetSelection(assetId: Long) {
        _selectedFolderAssetIds.value = if (assetId in _selectedFolderAssetIds.value) {
            _selectedFolderAssetIds.value - assetId
        } else {
            _selectedFolderAssetIds.value + assetId
        }
    }

    fun clearFolderAssetSelection() {
        _selectedFolderAssetIds.value = emptySet()
    }

    fun moveSelectedFolderAssets(
        targetLibraryId: Int,
        targetFolderPath: String,
        onComplete: (Result<MoveAssetsResponse>) -> Unit,
    ) {
        val ids = _selectedFolderAssetIds.value.toList()
        if (ids.isEmpty()) return
        viewModelScope.launch {
            try {
                val res = app.getApi().moveAssetsToFolder(
                    MoveAssetsRequest(
                        assetIds = ids,
                        targetLibraryId = targetLibraryId,
                        targetFolderPath = targetFolderPath,
                        createFolder = true,
                        moveCompanions = true,
                    ),
                )
                _selectedFolderAssetIds.value = emptySet()
                folderRefreshNonce.value = System.nanoTime()
                loadTab(ExploreTab.FOLDERS, force = true)
                onComplete(Result.success(res))
            } catch (e: Exception) {
                onComplete(Result.failure(e))
            }
        }
    }

    fun acceptGeoRecommendation(
        group: UntaggedGroup,
        lat: Double,
        lon: Double,
        placeName: String,
        onComplete: (String) -> Unit,
    ) {
        viewModelScope.launch {
            try {
                app.getApi().tagAssetsGeo(
                    GeoTagRequest(
                        assetIds = group.assetIds,
                        lat = lat,
                        lon = lon,
                        placeName = placeName,
                        writeExif = true,
                        background = true,
                    ),
                )
                _untaggedGroups.value = _untaggedGroups.value.filterNot { it.groupKey == group.groupKey }
                _totalUntagged.value = (_totalUntagged.value - group.photoCount).coerceAtLeast(0)
                onComplete("Tagged ${group.photoCount} photos (EXIF queued)")
            } catch (e: Exception) {
                onComplete("Failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun ignoreUntaggedGroup(
        group: UntaggedGroup,
        onComplete: (String) -> Unit,
    ) {
        viewModelScope.launch {
            try {
                app.getApi().ignoreUntagged(GeoIgnoreRequest(group.assetIds))
                _untaggedGroups.value = _untaggedGroups.value.filterNot { it.groupKey == group.groupKey }
                _totalUntagged.value = (_totalUntagged.value - group.photoCount).coerceAtLeast(0)
                onComplete("Ignored group")
            } catch (e: Exception) {
                onComplete("Ignore failed: ${ApiClientFactory.friendlyError(e)}")
            }
        }
    }

    fun markUntaggedGroupTagged(group: UntaggedGroup) {
        _untaggedGroups.value = _untaggedGroups.value.filterNot { it.groupKey == group.groupKey }
        _totalUntagged.value = (_totalUntagged.value - group.photoCount).coerceAtLeast(0)
    }

    fun popDrillDown(): Boolean {
        return when {
            _selectedFolderAssetIds.value.isNotEmpty() -> {
                _selectedFolderAssetIds.value = emptySet()
                true
            }
            _mapClusterQuery.value != null -> {
                _mapClusterQuery.value = null
                true
            }
            _selectedPerson.value != null -> {
                _selectedPerson.value = null
                true
            }
            _selectedCollection.value != null -> {
                _selectedCollection.value = null
                true
            }
            _folderStack.value.isNotEmpty() -> {
                _folderStack.value = _folderStack.value.dropLast(1)
                true
            }
            else -> false
        }
    }

    override fun onCleared() {
        mapDebouncer.cancel()
        folderSearchJob?.cancel()
        super.onCleared()
    }

    companion object {
        private const val KEY_TAB = "explore_tab"
        private const val KEY_FOLDER_SEARCH = "explore_folder_search"

        fun factory(app: MirrormereApp): ViewModelProvider.Factory =
            object : ViewModelProvider.Factory {
                @Suppress("UNCHECKED_CAST")
                override fun <T : ViewModel> create(
                    modelClass: Class<T>,
                    extras: CreationExtras,
                ): T {
                    return ExploreViewModel(extras.createSavedStateHandle(), app) as T
                }
            }
    }
}
