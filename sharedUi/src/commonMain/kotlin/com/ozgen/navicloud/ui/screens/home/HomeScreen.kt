package com.ozgen.navicloud.ui.screens.home

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.AutoFixHigh
import androidx.compose.material.icons.rounded.CleaningServices
import androidx.compose.material.icons.rounded.CloudDownload
import androidx.compose.material.icons.rounded.Dns
import androidx.compose.material.icons.rounded.EditNote
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.QueueMusic
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material.icons.rounded.Settings
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import androidx.navigation.NavController
import com.ozgen.navicloud.core.model.Song
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.ServerSource
import com.ozgen.navicloud.data.ai.AiDupGroupDto
import com.ozgen.navicloud.data.ai.AiPlaylistDto
import com.ozgen.navicloud.data.ai.AiRepository
import com.ozgen.navicloud.data.ai.AiStatusDto
import com.ozgen.navicloud.data.ai.AiTagProposalDto
import com.ozgen.navicloud.data.ai.AiYoutubeItemDto
import com.ozgen.navicloud.i18n.Strings
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import java.util.Calendar

private fun greeting(s: Strings): String = when (Calendar.getInstance().get(Calendar.HOUR_OF_DAY)) {
    in 5..11 -> s.homeGreetingMorning
    in 12..17 -> s.homeGreetingAfternoon
    else -> s.homeGreetingEvening
}

enum class HomeModal {
    NONE,
    PLAYLISTS_CUSTOM,
    VIBE_QUEUE,
    FIX_LIBRARY,
    TAGS_PREVIEW,
    DOWNLOAD,
    DUPLICATES_PREVIEW,
    AI_URL,
}

data class AiHomeUiState(
    val ready: Boolean = false,
    val online: Boolean = false,
    val llmModel: String = "",
    val whisperOk: Boolean = false,
    val musicFiles: Int = 0,
    val aiBaseUrl: String = "",
    val running: Boolean = false,
    val jobKind: String = "",
    val stage: String = "",
    val progress: Int = 0,
    val done: Int = 0,
    val total: Int = 0,
    val failed: Boolean = false,
    val error: String = "",
    val summary: String = "",
    val lastScanId: String = "",
    val created: List<AiPlaylistDto> = emptyList(),
    val navidromePlaylists: List<AiPlaylistDto> = emptyList(),
    val busyAction: Boolean = false,
    val modal: HomeModal = HomeModal.NONE,
    val tagScanId: String = "",
    val tagProposals: List<AiTagProposalDto> = emptyList(),
    val selectedTagFiles: Set<String> = emptySet(),
    val dupScanId: String = "",
    val dupGroups: List<AiDupGroupDto> = emptyList(),
    val selectedDupFiles: Set<String> = emptySet(),
    val ytResults: List<AiYoutubeItemDto> = emptyList(),
    val ytSearching: Boolean = false,
)

class AiHomeViewModel(
    private val ai: AiRepository?,
    private val repo: MusicRepository,
    private val player: PlayerController,
    private val servers: ServerSource,
) : ViewModel() {
    private val _state = MutableStateFlow(AiHomeUiState(aiBaseUrl = ai?.baseUrl.orEmpty()))
    val state: StateFlow<AiHomeUiState> = _state

    private var pollJob: Job? = null
    private var lastAutoOpenedScanId: String = ""

    init {
        refreshAll()
    }

    private suspend fun creds(): Pair<String, String>? {
        val server = runCatching { servers.activeServer.first() }.getOrNull() ?: return null
        ai?.syncWithNavidromeUrl(server.baseUrl)
        _state.update { it.copy(aiBaseUrl = ai?.baseUrl.orEmpty()) }
        return server.username to server.password
    }

    fun refreshAll() {
        if (ai == null) {
            _state.update { it.copy(ready = true, online = false, error = "AI сервис не подключён") }
            return
        }
        viewModelScope.launch {
            creds()
            val health = runCatching { ai.health() }.getOrNull()
            runCatching { ai.status() }
                .onSuccess { st ->
                    _state.update { cur ->
                        applyStatus(
                            cur.copy(
                                ready = true,
                                online = health != null,
                                llmModel = health?.llm_model.orEmpty(),
                                whisperOk = health?.whisper_ok ?: false,
                                musicFiles = health?.music_files ?: 0,
                                aiBaseUrl = ai.baseUrl,
                            ),
                            st,
                        )
                    }
                    if (st.status == "running") startPolling()
                }
                .onFailure { e ->
                    _state.update {
                        it.copy(
                            ready = true,
                            online = false,
                            aiBaseUrl = ai.baseUrl,
                            error = "Нет связи с AI-сервером (${ai.baseUrl}): ${e.message ?: "ошибка"}",
                        )
                    }
                }
        }
    }

    fun openModal(modal: HomeModal) {
        _state.update { it.copy(modal = modal, error = "") }
        if (modal == HomeModal.PLAYLISTS_CUSTOM) loadNavidromePlaylists()
    }

    fun closeModal() {
        _state.update { it.copy(modal = HomeModal.NONE) }
    }

    fun setAiUrl(url: String) {
        ai?.setCustomBaseUrl(url)
        _state.update { it.copy(modal = HomeModal.NONE, aiBaseUrl = ai?.baseUrl.orEmpty(), error = "") }
        refreshAll()
    }

    private fun loadNavidromePlaylists() {
        if (ai == null) return
        viewModelScope.launch {
            val c = creds() ?: return@launch
            runCatching { ai.listPlaylists(c.first, c.second) }
                .onSuccess { list -> _state.update { it.copy(navidromePlaylists = list) } }
        }
    }

    private fun applyStatus(cur: AiHomeUiState, st: AiStatusDto): AiHomeUiState = cur.copy(
        ready = true,
        running = st.status == "running",
        jobKind = st.kind,
        stage = st.stage,
        progress = st.progress,
        done = st.done,
        total = st.total,
        failed = st.status == "failed",
        error = st.error,
        summary = st.summary,
        lastScanId = st.scan_id,
        created = if (st.playlists_created.isNotEmpty()) st.playlists_created else cur.created,
    )

    private fun launchJob(call: suspend (String, String) -> Unit) {
        if (ai == null) return
        viewModelScope.launch {
            val c = creds()
            if (c == null) {
                _state.update { it.copy(error = "Нет активного сервера Navidrome") }
                return@launch
            }
            _state.update { it.copy(error = "", modal = HomeModal.NONE) }
            runCatching { call(c.first, c.second) }
                .onSuccess { startPolling() }
                .onFailure { e -> _state.update { it.copy(error = e.message ?: "Ошибка запуска") } }
        }
    }

    fun runAutoPlaylists(maxPlaylists: Int = 12) = launchJob { u, p ->
        ai!!.autoPlaylists(u, p, maxPlaylists)
    }

    fun runFixAllLibrary(
        fixTags: Boolean,
        fixLyrics: Boolean,
        onlyNeeded: Boolean,
        useWhisper: Boolean,
        lyricsLimit: Int,
    ) = launchJob { u, p ->
        ai!!.fixAllLibrary(u, p, fixTags, fixLyrics, onlyNeeded, useWhisper, lyricsLimit)
    }

    fun runPromptPlaylist(prompt: String, customName: String = "") = launchJob { u, p ->
        ai!!.promptPlaylist(u, p, prompt, customName)
    }

    fun runImprovePlaylist(playlistId: String, instruction: String) = launchJob { u, p ->
        ai!!.improvePlaylist(u, p, playlistId, instruction)
    }

    fun runTagScan(onlyNeeded: Boolean) = launchJob { u, p ->
        ai!!.scanTags(u, p, onlyNeeded)
    }

    fun runLyricsBatch(onlyMissing: Boolean, useWhisper: Boolean, limit: Int) = launchJob { u, p ->
        ai!!.batchLyrics(u, p, onlyMissing, useWhisper, limit)
    }

    fun runDownloadFetch(url: String) = launchJob { u, p ->
        ai!!.fetchDownload(u, p, url)
    }

    fun runDuplicatesScan() = launchJob { u, p ->
        ai!!.scanDuplicates(u, p)
    }

    fun searchYoutube(query: String) {
        if (ai == null || query.isBlank()) return
        viewModelScope.launch {
            val c = creds() ?: return@launch
            _state.update { it.copy(ytSearching = true, error = "") }
            runCatching { ai.searchDownload(c.first, c.second, query) }
                .onSuccess { items -> _state.update { it.copy(ytSearching = false, ytResults = items) } }
                .onFailure { e -> _state.update { it.copy(ytSearching = false, error = e.message ?: "Ошибка поиска") } }
        }
    }

    fun runVibeQueue(prompt: String) {
        if (ai == null || prompt.isBlank()) return
        viewModelScope.launch {
            val c = creds() ?: return@launch
            _state.update { it.copy(busyAction = true, error = "") }
            runCatching {
                val res = ai.vibeQueue(c.first, c.second, prompt, 20)
                val all = collectAllSongs()
                val byId = all.associateBy { it.id }
                val queue = res.song_ids.mapNotNull { byId[it] }
                if (queue.isEmpty()) error("Треки не найдены в Navidrome")
                player.play(queue, context = PlaybackContext.AllSongs, contextLabel = "AI · ${res.title}")
                res
            }.onSuccess { res ->
                _state.update {
                    it.copy(
                        busyAction = false,
                        modal = HomeModal.NONE,
                        summary = "Включена AI-очередь «${res.title}» (${res.song_ids.size} треков)",
                    )
                }
            }.onFailure { e ->
                _state.update { it.copy(busyAction = false, error = e.message ?: "Не удалось собрать очередь") }
            }
        }
    }

    private suspend fun collectAllSongs(): List<Song> {
        val out = ArrayList<Song>()
        var offset = 0
        while (true) {
            val batch = repo.allSongs(offset = offset, size = 200, force = false)
            if (batch.isEmpty()) break
            out.addAll(batch)
            if (batch.size < 200) break
            offset += 200
        }
        return out
    }

    fun openTagPreview(scanId: String = _state.value.lastScanId) {
        if (ai == null || scanId.isBlank()) return
        viewModelScope.launch {
            val c = creds() ?: return@launch
            _state.update { it.copy(busyAction = true, error = "") }
            runCatching { ai.getTagScan(scanId, c.first, c.second) }
                .onSuccess { res ->
                    _state.update {
                        it.copy(
                            busyAction = false,
                            tagScanId = res.scan_id,
                            tagProposals = res.items,
                            selectedTagFiles = res.items.map { item -> item.rel_path }.toSet(),
                            modal = HomeModal.TAGS_PREVIEW,
                        )
                    }
                }
                .onFailure { e -> _state.update { it.copy(busyAction = false, error = e.message ?: "Скан не найден") } }
        }
    }

    fun toggleTagFile(relPath: String) {
        _state.update { cur ->
            val next = if (relPath in cur.selectedTagFiles) cur.selectedTagFiles - relPath else cur.selectedTagFiles + relPath
            cur.copy(selectedTagFiles = next)
        }
    }

    fun selectAllTagFiles(select: Boolean) {
        _state.update { cur ->
            cur.copy(selectedTagFiles = if (select) cur.tagProposals.map { it.rel_path }.toSet() else emptySet())
        }
    }

    fun applySelectedTags() {
        val cur = _state.value
        if (cur.tagScanId.isBlank() || cur.selectedTagFiles.isEmpty()) return
        launchJob { u, p ->
            ai!!.applyTags(u, p, cur.tagScanId, cur.selectedTagFiles.toList())
        }
    }

    fun openDuplicatesPreview(scanId: String = _state.value.lastScanId) {
        if (ai == null || scanId.isBlank()) return
        viewModelScope.launch {
            val c = creds() ?: return@launch
            _state.update { it.copy(busyAction = true, error = "") }
            runCatching { ai.getDuplicateScan(scanId, c.first, c.second) }
                .onSuccess { res ->
                    val allRem = res.groups.flatMap { g -> g.remove.map { it.rel_path } }.toSet()
                    _state.update {
                        it.copy(
                            busyAction = false,
                            dupScanId = res.scan_id,
                            dupGroups = res.groups,
                            selectedDupFiles = allRem,
                            modal = HomeModal.DUPLICATES_PREVIEW,
                        )
                    }
                }
                .onFailure { e -> _state.update { it.copy(busyAction = false, error = e.message ?: "Скан дублей не найден") } }
        }
    }

    fun toggleDupFile(relPath: String) {
        _state.update { cur ->
            val next = if (relPath in cur.selectedDupFiles) cur.selectedDupFiles - relPath else cur.selectedDupFiles + relPath
            cur.copy(selectedDupFiles = next)
        }
    }

    fun applySelectedDuplicates() {
        val cur = _state.value
        if (cur.dupScanId.isBlank() || cur.selectedDupFiles.isEmpty()) return
        launchJob { u, p ->
            ai!!.applyDuplicates(u, p, cur.dupScanId, cur.selectedDupFiles.toList())
        }
    }

    private fun startPolling() {
        if (ai == null) return
        pollJob?.cancel()
        pollJob = viewModelScope.launch {
            var failures = 0
            while (true) {
                val st = runCatching { ai.status() }.getOrNull()
                if (st == null) {
                    failures++
                    if (failures >= 5) break
                    delay(2500)
                    continue
                }
                failures = 0
                _state.update { applyStatus(it, st) }
                if (st.status != "running") {
                    if (st.status == "done") {
                        if (st.kind in setOf(
                                "tags_apply",
                                "library_fix_all",
                                "lyrics_batch",
                                "download",
                                "duplicates_apply",
                                "playlists_auto",
                                "playlists_prompt",
                                "playlists_improve",
                            )
                        ) {
                            runCatching { repo.invalidateLibraryCache() }
                        }
                        if (st.scan_id.isNotBlank() && st.scan_id != lastAutoOpenedScanId) {
                            lastAutoOpenedScanId = st.scan_id
                            if (st.kind == "tags_scan") openTagPreview(st.scan_id)
                            else if (st.kind == "duplicates_scan") openDuplicatesPreview(st.scan_id)
                        }
                    }
                    break
                }
                delay(2000)
            }
        }
    }

    fun playPlaylist(pl: AiPlaylistDto) {
        val name = pl.name.orEmpty()
        viewModelScope.launch {
            val id = pl.id?.takeIf { it.isNotBlank() } ?: run {
                val list = runCatching { repo.playlists(force = true) }.getOrDefault(emptyList())
                list.firstOrNull { it.name == name }?.id
            } ?: return@launch
            val detail = runCatching { repo.playlist(id, force = true) }.getOrNull() ?: return@launch
            if (detail.songs.isEmpty()) return@launch
            player.play(detail.songs, context = PlaybackContext.Playlist(id), contextLabel = detail.playlist.name)
        }
    }
}

private data class ActionTileSpec(
    val title: String,
    val subtitle: String,
    val icon: ImageVector,
    val onClick: () -> Unit,
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(
    navController: NavController,
    vm: AiHomeViewModel = containerViewModel { AiHomeViewModel(it.ai, it.music, it.player, it.servers) },
) {
    val state by vm.state.collectAsStateWithLifecycle()
    val strings = LocalStrings.current

    val tiles = listOf(
        ActionTileSpec(
            title = "Собрать плейлисты",
            subtitle = "Сама разберёт библиотеку на все возможные плейлисты",
            icon = Icons.Rounded.QueueMusic,
            onClick = { vm.runAutoPlaylists(12) },
        ),
        ActionTileSpec(
            title = "Свой / улучшить",
            subtitle = "Плейлист по запросу или докрутка существующего",
            icon = Icons.Rounded.EditNote,
            onClick = { vm.openModal(HomeModal.PLAYLISTS_CUSTOM) },
        ),
        ActionTileSpec(
            title = "AI-очередь",
            subtitle = "Включить музыку под вайб прямо сейчас",
            icon = Icons.Rounded.AutoAwesome,
            onClick = { vm.openModal(HomeModal.VIBE_QUEUE) },
        ),
        ActionTileSpec(
            title = "Теги, обложки и тексты",
            subtitle = "Названия, артисты, альбом, год, жанр, обложка и тексты",
            icon = Icons.Rounded.AutoFixHigh,
            onClick = { vm.openModal(HomeModal.FIX_LIBRARY) },
        ),
        ActionTileSpec(
            title = "Скачать трек",
            subtitle = "Поиск или ссылка YouTube сразу с тегами и обложкой",
            icon = Icons.Rounded.CloudDownload,
            onClick = { vm.openModal(HomeModal.DOWNLOAD) },
        ),
        ActionTileSpec(
            title = "Найти дубли",
            subtitle = "Chromaprint-скан и перенос в корзину",
            icon = Icons.Rounded.CleaningServices,
            onClick = { vm.runDuplicatesScan() },
        ),
    )

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 28.dp),
    ) {
        item {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 14.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        greeting(strings),
                        style = MaterialTheme.typography.headlineMedium,
                    )
                    val statusLine = when {
                        !state.ready -> "Подключение к AI-серверу..."
                        state.online -> buildString {
                            append(state.llmModel.ifBlank { "LLM .122" })
                            if (state.musicFiles > 0) append(" · ${state.musicFiles} треков")
                            if (state.whisperOk) append(" · Whisper")
                        }
                        else -> "AI-сервер недоступен"
                    }
                    Text(
                        statusLine,
                        style = MaterialTheme.typography.bodySmall,
                        color = if (state.online) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                IconButton(onClick = { vm.refreshAll() }) {
                    Icon(Icons.Rounded.Refresh, contentDescription = strings.commonRefresh, tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                IconButton(onClick = { vm.openModal(HomeModal.AI_URL) }) {
                    Icon(Icons.Rounded.Settings, contentDescription = "AI сервер", tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                IconButton(onClick = { navController.navigate("servers") }) {
                    Icon(Icons.Rounded.Dns, contentDescription = strings.homeServers, tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }

        if (state.running || state.error.isNotBlank() || state.summary.isNotBlank() || state.busyAction) {
            item {
                Card(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 16.dp, vertical = 6.dp),
                    shape = RoundedCornerShape(18.dp),
                    colors = CardDefaults.cardColors(
                        containerColor = if (state.failed || state.error.isNotBlank()) {
                            MaterialTheme.colorScheme.errorContainer
                        } else {
                            MaterialTheme.colorScheme.surfaceContainerHigh
                        },
                    ),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (state.running || state.busyAction) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                                Spacer(Modifier.width(10.dp))
                                Text(
                                    state.stage.ifBlank { "Выполняется задача..." },
                                    style = MaterialTheme.typography.titleSmall,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                            if (state.running) {
                                LinearProgressIndicator(
                                    progress = { (state.progress / 100f).coerceIn(0f, 1f) },
                                    modifier = Modifier.fillMaxWidth(),
                                )
                                if (state.total > 0) {
                                    Text(
                                        "${state.done} / ${state.total} (${state.progress}%)",
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                            }
                        } else {
                            if (state.summary.isNotBlank()) {
                                Text(state.summary, style = MaterialTheme.typography.bodyMedium)
                            }
                            if (state.error.isNotBlank()) {
                                Text(
                                    state.error,
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onErrorContainer,
                                )
                            }
                            if (state.lastScanId.isNotBlank() && state.jobKind == "tags_scan") {
                                Button(onClick = { vm.openTagPreview() }) {
                                    Text("Открыть предпросмотр тегов")
                                }
                            } else if (state.lastScanId.isNotBlank() && state.jobKind == "duplicates_scan") {
                                Button(onClick = { vm.openDuplicatesPreview() }) {
                                    Text("Открыть список дублей")
                                }
                            }
                        }
                    }
                }
            }
        }

        item {
            BoxWithConstraints(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 8.dp),
            ) {
                val cols = if (maxWidth >= 680.dp) 3 else 2
                val rows = tiles.chunked(cols)
                Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    rows.forEach { rowTiles ->
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            rowTiles.forEach { tile ->
                                ActionTileCard(
                                    tile = tile,
                                    enabled = !state.running && !state.busyAction,
                                    modifier = Modifier.weight(1f),
                                )
                            }
                            repeat(cols - rowTiles.size) {
                                Spacer(Modifier.weight(1f))
                            }
                        }
                    }
                }
            }
        }

        if (state.created.isNotEmpty()) {
            item {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 16.dp, vertical = 10.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text("Собранные AI-плейлисты", style = MaterialTheme.typography.titleMedium)
                    state.created.forEach { p ->
                        Card(
                            shape = RoundedCornerShape(16.dp),
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable {
                                    val pid = p.id
                                    if (!pid.isNullOrBlank()) navController.navigate("playlist/$pid")
                                },
                        ) {
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .padding(horizontal = 16.dp, vertical = 8.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Column(Modifier.weight(1f)) {
                                    Text(p.name.orEmpty(), style = MaterialTheme.typography.titleSmall)
                                    val sub = buildString {
                                        append("${p.songs} треков")
                                        if (p.description.isNotBlank()) append(" · ${p.description}")
                                    }
                                    Text(
                                        sub,
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        maxLines = 2,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                IconButton(onClick = { vm.playPlaylist(p) }) {
                                    Icon(Icons.Rounded.PlayArrow, contentDescription = strings.commonPlay)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    when (state.modal) {
        HomeModal.NONE -> {}
        HomeModal.PLAYLISTS_CUSTOM -> PlaylistsCustomDialog(state, vm)
        HomeModal.VIBE_QUEUE -> VibeQueueDialog(state, vm)
        HomeModal.FIX_LIBRARY -> FixLibraryDialog(vm)
        HomeModal.TAGS_PREVIEW -> TagsPreviewDialog(state, vm)
        HomeModal.DOWNLOAD -> DownloadDialog(state, vm)
        HomeModal.DUPLICATES_PREVIEW -> DuplicatesPreviewDialog(state, vm)
        HomeModal.AI_URL -> AiUrlDialog(state.aiBaseUrl, vm)
    }
}

@Composable
private fun ActionTileCard(
    tile: ActionTileSpec,
    enabled: Boolean,
    modifier: Modifier = Modifier,
) {
    Card(
        modifier = modifier
            .heightIn(min = 122.dp)
            .clickable(enabled = enabled, onClick = tile.onClick),
        shape = RoundedCornerShape(18.dp),
        colors = CardDefaults.cardColors(
            containerColor = MaterialTheme.colorScheme.surfaceContainer,
        ),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(
                tile.icon,
                contentDescription = null,
                tint = if (enabled) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.size(26.dp),
            )
            Text(
                tile.title,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                tile.subtitle,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 3,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun PlaylistsCustomDialog(state: AiHomeUiState, vm: AiHomeViewModel) {
    var mode by remember { mutableIntStateOf(0) }
    var prompt by remember { mutableStateOf("") }
    var customName by remember { mutableStateOf("") }
    var selectedPlId by remember { mutableStateOf("") }
    var improveInstr by remember { mutableStateOf("") }

    AlertDialog(
        onDismissRequest = { vm.closeModal() },
        title = { Text("Свой / улучшить плейлист") },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    FilterChip(selected = mode == 0, onClick = { mode = 0 }, label = { Text("По запросу") })
                    FilterChip(selected = mode == 1, onClick = { mode = 1 }, label = { Text("Улучшить") })
                }

                when (mode) {
                    0 -> {
                        OutlinedTextField(
                            value = prompt,
                            onValueChange = { prompt = it },
                            label = { Text("Какой плейлист собрать?") },
                            placeholder = { Text("Напр. меланхоличный вечерний русский рэп") },
                            modifier = Modifier.fillMaxWidth(),
                        )
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            listOf("Меланхоличный вечер", "Жёсткий кач", "Рок и гитары", "Ностальгия").forEach { chip ->
                                AssistChip(onClick = { prompt = chip }, label = { Text(chip) })
                            }
                        }
                        OutlinedTextField(
                            value = customName,
                            onValueChange = { customName = it },
                            label = { Text("Название (необязательно)") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    else -> {
                        if (state.navidromePlaylists.isEmpty()) {
                            Text("Загружаю список плейлистов...", style = MaterialTheme.typography.bodySmall)
                        } else {
                            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                state.navidromePlaylists.take(12).forEach { pl ->
                                    val pid = pl.id.orEmpty()
                                    val picked = pid == selectedPlId
                                    FilterChip(
                                        selected = picked,
                                        onClick = { selectedPlId = pid },
                                        label = { Text("${pl.name.orEmpty()} (${pl.songs})") },
                                    )
                                }
                            }
                        }
                        OutlinedTextField(
                            value = improveInstr,
                            onValueChange = { improveInstr = it },
                            label = { Text("Что улучшить?") },
                            placeholder = { Text("Убери лишнее, добавь подходящие, выстрой порядок") },
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                }
            }
        },
        confirmButton = {
            Button(
                onClick = {
                    if (mode == 0) vm.runPromptPlaylist(prompt, customName)
                    else vm.runImprovePlaylist(selectedPlId, improveInstr)
                },
                enabled = if (mode == 0) prompt.isNotBlank() else selectedPlId.isNotBlank(),
            ) {
                Text(if (mode == 0) "Собрать" else "Улучшить")
            }
        },
        dismissButton = { TextButton(onClick = { vm.closeModal() }) { Text("Отмена") } },
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun VibeQueueDialog(state: AiHomeUiState, vm: AiHomeViewModel) {
    var prompt by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = { if (!state.busyAction) vm.closeModal() },
        title = { Text("AI-очередь по вайбу") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                OutlinedTextField(
                    value = prompt,
                    onValueChange = { prompt = it },
                    label = { Text("Что хочешь послушать?") },
                    placeholder = { Text("Напр. спокойный фон на ночь") },
                    modifier = Modifier.fillMaxWidth(),
                )
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    listOf("Спокойный фон", "Бодрый кач", "Русский рэп", "Грустное", "Рок").forEach { chip ->
                        AssistChip(onClick = { prompt = chip }, label = { Text(chip) })
                    }
                }
                if (state.busyAction) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                        Spacer(Modifier.width(10.dp))
                        Text("Нейронка собирает очередь...", style = MaterialTheme.typography.bodySmall)
                    }
                }
                if (state.error.isNotBlank()) {
                    Text(state.error, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                }
            }
        },
        confirmButton = {
            Button(
                onClick = { vm.runVibeQueue(prompt) },
                enabled = prompt.isNotBlank() && !state.busyAction,
            ) { Text("Включить") }
        },
        dismissButton = {
            TextButton(onClick = { vm.closeModal() }, enabled = !state.busyAction) { Text("Отмена") }
        },
    )
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun FixLibraryDialog(vm: AiHomeViewModel) {
    var fixTags by remember { mutableStateOf(true) }
    var fixLyrics by remember { mutableStateOf(true) }
    var onlyNeeded by remember { mutableStateOf(true) }
    var useWhisper by remember { mutableStateOf(false) }
    var lyricsLimit by remember { mutableIntStateOf(0) }

    AlertDialog(
        onDismissRequest = { vm.closeModal() },
        title = { Text("Теги, обложки и тексты") },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Text(
                    "Очищает названия и артистов от мусора, подтягивает альбом, год, жанр и обложки (Deezer/iTunes), затем ищет тексты песен (LRCLIB + поиск нейронки через SearXNG) и запускает рескан Navidrome.",
                    style = MaterialTheme.typography.bodySmall,
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Теги и обложки", Modifier.weight(1f))
                    Switch(checked = fixTags, onCheckedChange = { fixTags = it })
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Тексты песен (LRCLIB + SearXNG)", Modifier.weight(1f))
                    Switch(checked = fixLyrics, onCheckedChange = { fixLyrics = it })
                }
                if (fixLyrics) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text("Whisper, если не нашлось в поиске", Modifier.weight(1f))
                        Switch(checked = useWhisper, onCheckedChange = { useWhisper = it })
                    }
                    Text("Лимит треков для текстов:", style = MaterialTheme.typography.labelMedium)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf(0 to "Все", 20 to "20", 50 to "50").forEach { (n, label) ->
                            FilterChip(selected = lyricsLimit == n, onClick = { lyricsLimit = n }, label = { Text(label) })
                        }
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Только проблемные / пустые", Modifier.weight(1f))
                    Switch(checked = onlyNeeded, onCheckedChange = { onlyNeeded = it })
                }
            }
        },
        confirmButton = {
            Button(
                onClick = { vm.runFixAllLibrary(fixTags, fixLyrics, onlyNeeded, useWhisper, lyricsLimit) },
                enabled = fixTags || fixLyrics,
            ) { Text("Запустить") }
        },
        dismissButton = {
            Row {
                OutlinedButton(onClick = { vm.runTagScan(onlyNeeded) }) { Text("Превью тегов") }
                Spacer(Modifier.width(6.dp))
                TextButton(onClick = { vm.closeModal() }) { Text("Отмена") }
            }
        },
    )
}

@Composable
private fun TagsPreviewDialog(state: AiHomeUiState, vm: AiHomeViewModel) {
    AlertDialog(
        onDismissRequest = { vm.closeModal() },
        title = { Text("Правки тегов (${state.selectedTagFiles.size}/${state.tagProposals.size})") },
        text = {
            Column(Modifier.fillMaxWidth().heightIn(max = 440.dp)) {
                if (state.tagProposals.isEmpty()) {
                    Text("Все теги уже в порядке!", style = MaterialTheme.typography.bodyMedium)
                } else {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TextButton(onClick = { vm.selectAllTagFiles(true) }) { Text("Выбрать все") }
                        TextButton(onClick = { vm.selectAllTagFiles(false) }) { Text("Снять все") }
                    }
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(state.tagProposals, key = { it.rel_path }) { item ->
                            val checked = item.rel_path in state.selectedTagFiles
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .clickable { vm.toggleTagFile(item.rel_path) }
                                    .padding(vertical = 4.dp),
                            ) {
                                Row(verticalAlignment = Alignment.Top) {
                                    Checkbox(checked = checked, onCheckedChange = { vm.toggleTagFile(item.rel_path) })
                                    Column(Modifier.weight(1f)) {
                                        Text(
                                            "Было: ${item.old_artist.ifBlank { "?" }} — ${item.old_title.ifBlank { item.filename }}",
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        Text(
                                            "Стало: ${item.new_artist} — ${item.new_title}",
                                            style = MaterialTheme.typography.bodyMedium,
                                            fontWeight = FontWeight.SemiBold,
                                            maxLines = 2,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                        val meta = listOfNotNull(
                                            item.new_album.takeIf { it.isNotBlank() },
                                            item.new_year.takeIf { it.isNotBlank() },
                                            item.new_genre.takeIf { it.isNotBlank() },
                                            if ("cover" in item.changed_fields) "обложка ✓" else null,
                                        ).joinToString(" · ")
                                        if (meta.isNotBlank()) {
                                            Text(
                                                meta,
                                                style = MaterialTheme.typography.labelSmall,
                                                color = MaterialTheme.colorScheme.primary,
                                            )
                                        }
                                    }
                                }
                                HorizontalDivider(Modifier.padding(top = 6.dp))
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            if (state.tagProposals.isNotEmpty()) {
                Button(
                    onClick = { vm.applySelectedTags() },
                    enabled = state.selectedTagFiles.isNotEmpty(),
                ) { Text("Применить (${state.selectedTagFiles.size})") }
            }
        },
        dismissButton = { TextButton(onClick = { vm.closeModal() }) { Text("Закрыть") } },
    )
}

@Composable
private fun DownloadDialog(state: AiHomeUiState, vm: AiHomeViewModel) {
    var input by remember { mutableStateOf("") }
    val isUrl = input.trim().startsWith("http://") || input.trim().startsWith("https://")

    AlertDialog(
        onDismissRequest = { vm.closeModal() },
        title = { Text("Скачать трек в Navidrome") },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth().heightIn(max = 420.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                OutlinedTextField(
                    value = input,
                    onValueChange = { input = it },
                    label = { Text("Ссылка YouTube или название трека") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (isUrl) {
                        Button(
                            onClick = { vm.runDownloadFetch(input.trim()) },
                            modifier = Modifier.weight(1f),
                        ) { Text("Скачать") }
                    } else {
                        Button(
                            onClick = { vm.searchYoutube(input.trim()) },
                            enabled = input.isNotBlank() && !state.ytSearching,
                            modifier = Modifier.weight(1f),
                        ) { Text(if (state.ytSearching) "Ищу..." else "Найти на YouTube") }
                    }
                }
                if (state.ytSearching) {
                    Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp)
                    }
                }
                if (state.error.isNotBlank()) {
                    Text(state.error, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                }
                if (state.ytResults.isNotEmpty()) {
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        items(state.ytResults, key = { it.id }) { item ->
                            Card(
                                shape = RoundedCornerShape(12.dp),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clickable { vm.runDownloadFetch(item.url) },
                            ) {
                                Row(
                                    Modifier.fillMaxWidth().padding(10.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Column(Modifier.weight(1f)) {
                                        Text(item.title, style = MaterialTheme.typography.bodyMedium, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                        val dur = if (item.duration > 0) "${item.duration / 60}:${(item.duration % 60).toString().padStart(2, '0')}" else ""
                                        Text(
                                            listOf(item.channel, dur).filter { it.isNotBlank() }.joinToString(" · "),
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                    Icon(Icons.Rounded.CloudDownload, contentDescription = "Скачать", tint = MaterialTheme.colorScheme.primary)
                                }
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {},
        dismissButton = { TextButton(onClick = { vm.closeModal() }) { Text("Закрыть") } },
    )
}

@Composable
private fun DuplicatesPreviewDialog(state: AiHomeUiState, vm: AiHomeViewModel) {
    AlertDialog(
        onDismissRequest = { vm.closeModal() },
        title = { Text("Найденные дубли (${state.dupGroups.size})") },
        text = {
            Column(Modifier.fillMaxWidth().heightIn(max = 420.dp)) {
                if (state.dupGroups.isEmpty()) {
                    Text("Дублей не найдено — библиотека чистая.", style = MaterialTheme.typography.bodyMedium)
                } else {
                    LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        items(state.dupGroups) { group ->
                            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text(
                                    "Оставить: ${group.keep.rel_path} (${group.keep.bitrate / 1000} kbps)",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.primary,
                                    fontWeight = FontWeight.SemiBold,
                                )
                                group.remove.forEach { rem ->
                                    val checked = rem.rel_path in state.selectedDupFiles
                                    Row(
                                        Modifier
                                            .fillMaxWidth()
                                            .clickable { vm.toggleDupFile(rem.rel_path) },
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        Checkbox(checked = checked, onCheckedChange = { vm.toggleDupFile(rem.rel_path) })
                                        Text(
                                            "${rem.rel_path} (${rem.bitrate / 1000} kbps)",
                                            style = MaterialTheme.typography.bodySmall,
                                            modifier = Modifier.weight(1f),
                                        )
                                    }
                                }
                                HorizontalDivider()
                            }
                        }
                    }
                }
            }
        },
        confirmButton = {
            if (state.dupGroups.isNotEmpty()) {
                Button(
                    onClick = { vm.applySelectedDuplicates() },
                    enabled = state.selectedDupFiles.isNotEmpty(),
                ) { Text("В корзину (${state.selectedDupFiles.size})") }
            }
        },
        dismissButton = { TextButton(onClick = { vm.closeModal() }) { Text("Закрыть") } },
    )
}

@Composable
private fun AiUrlDialog(currentUrl: String, vm: AiHomeViewModel) {
    var value by remember(currentUrl) { mutableStateOf(currentUrl) }
    AlertDialog(
        onDismissRequest = { vm.closeModal() },
        title = { Text("Адрес AI-сервера") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    "По умолчанию подхватывается порт 4534 на хосте Navidrome (192.168.31.82:4534).",
                    style = MaterialTheme.typography.bodySmall,
                )
                OutlinedTextField(
                    value = value,
                    onValueChange = { value = it },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            Button(onClick = { vm.setAiUrl(value) }) { Text("Сохранить") }
        },
        dismissButton = {
            Row {
                OutlinedButton(onClick = { vm.setAiUrl("") }) { Text("Сброс") }
                Spacer(Modifier.width(8.dp))
                TextButton(onClick = { vm.closeModal() }) { Text("Отмена") }
            }
        },
    )
}
