package com.ozgen.navicloud.ui.screens.home

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AutoAwesome
import androidx.compose.material.icons.rounded.Dns
import androidx.compose.material.icons.rounded.PlayArrow
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.delay
import kotlinx.coroutines.Job
import com.ozgen.navicloud.playback.PlayerController
import com.ozgen.navicloud.playback.PlaybackContext
import com.ozgen.navicloud.data.MusicRepository
import com.ozgen.navicloud.data.ServerSource
import com.ozgen.navicloud.core.model.Playlist
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.ViewModel
import androidx.navigation.NavController
import com.ozgen.navicloud.i18n.Strings
import com.ozgen.navicloud.ui.containerViewModel
import com.ozgen.navicloud.ui.i18n.LocalStrings
import java.util.Calendar

private fun greeting(s: Strings): String = when (Calendar.getInstance().get(Calendar.HOUR_OF_DAY)) {
    in 5..11 -> s.homeGreetingMorning
    in 12..17 -> s.homeGreetingAfternoon
    else -> s.homeGreetingEvening
}

data class AiPlaylistRow(
    val id: String?,
    val name: String,
    val songs: Int,
)

data class AiHomeUiState(
    val ready: Boolean = false,
    val running: Boolean = false,
    val stage: String = "",
    val progress: Int = 0,
    val total: Int = 0,
    val done: Int = 0,
    val failed: Boolean = false,
    val error: String = "",
    val created: List<AiPlaylistRow> = emptyList(),
)

class AiHomeViewModel(
    private val ai: com.ozgen.navicloud.data.ai.AiRepository?,
    private val repo: MusicRepository,
    private val player: PlayerController,
    private val servers: ServerSource,
) : ViewModel() {
    private val _state = MutableStateFlow(AiHomeUiState())
    val state: StateFlow<AiHomeUiState> = _state

    private var pollJob: Job? = null

    init {
        refreshStatus()
    }

    fun refreshStatus() {
        if (ai == null) {
            _state.value = AiHomeUiState(ready = true, failed = true, error = "AI servisi bağlı değil")
            return
        }
        viewModelScope.launch {
            runCatching { ai.status() }
                .onSuccess { st ->
                    _state.update { applyDto(st) }
                    if (st.status == "running") startPolling()
                }
                .onFailure { e ->
                    _state.update { it.copy(ready = true, error = e.message ?: "?") }
                }
        }
    }

    private fun applyDto(st: com.ozgen.navicloud.data.ai.AiStatusDto): AiHomeUiState = AiHomeUiState(
        ready = true,
        running = st.status == "running",
        stage = st.stage,
        progress = st.progress,
        total = st.total,
        done = st.done,
        failed = st.status == "failed",
        error = st.error,
        created = st.playlists_created.map { AiPlaylistRow(it.id, it.name ?: "", it.songs) },
    )

    fun runPlaylists() {
        if (ai == null) return
        viewModelScope.launch {
            _state.update { it.copy(error = "") }
            val server = runCatching { servers.activeServer.first() }.getOrNull()
            if (server == null) {
                _state.update { it.copy(error = "Нет активного сервера") }
                return@launch
            }
            runCatching { ai.runPlaylists(server.username, server.password) }
                .onSuccess { ack ->
                    if (!ack.error.isNullOrBlank()) {
                        _state.update { it.copy(error = ack.error ?: "?") }
                    } else {
                        startPolling()
                    }
                }
                .onFailure { e -> _state.update { it.copy(error = e.message ?: "?") } }
        }
    }

    private fun startPolling() {
        if (ai == null) return
        pollJob?.cancel()
        pollJob = viewModelScope.launch {
            while (true) {
                val st = runCatching { ai.status() }.getOrNull() ?: break
                _state.update { applyDto(st) }
                if (st.status != "running") break
                delay(3000)
            }
        }
    }

    fun playCreated(name: String) {
        if (name.isBlank()) return
        viewModelScope.launch {
            val playlists = runCatching { repo.playlists(force = true) }.getOrDefault(emptyList())
            val target = playlists.firstOrNull { it.name == name } ?: return@launch
            val detail = runCatching { repo.playlist(target.id, force = true) }.getOrNull() ?: return@launch
            if (detail.songs.isEmpty()) return@launch
            player.play(detail.songs, context = PlaybackContext.Playlist(target.id), contextLabel = target.name)
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(
    navController: NavController,
    vm: AiHomeViewModel = containerViewModel { AiHomeViewModel(it.ai, it.music, it.player, it.servers) },
) {
    val state by vm.state.collectAsStateWithLifecycle()
    val strings = LocalStrings.current

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 24.dp),
    ) {
        item {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 16.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    greeting(strings),
                    style = MaterialTheme.typography.headlineMedium,
                    modifier = Modifier.weight(1f),
                )
                IconButton(onClick = { vm.refreshStatus() }) {
                    Icon(Icons.Rounded.Refresh, contentDescription = strings.commonRefresh, tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                IconButton(onClick = { navController.navigate("servers") }) {
                    Icon(
                        Icons.Rounded.Dns,
                        contentDescription = strings.homeServers,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }

        item {
            Card(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 8.dp),
                shape = RoundedCornerShape(20.dp),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer),
            ) {
                Column(Modifier.padding(20.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(Icons.Rounded.AutoAwesome, contentDescription = null, tint = MaterialTheme.colorScheme.onPrimaryContainer)
                        Spacer(Modifier.width(8.dp))
                        Text(strings.aiTitle, style = MaterialTheme.typography.titleLarge, color = MaterialTheme.colorScheme.onPrimaryContainer)
                    }
                    Spacer(Modifier.height(6.dp))
                    Text(
                        strings.aiSubtitle,
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onPrimaryContainer.copy(alpha = 0.8f),
                    )
                }
            }
        }

        item {
            Card(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 8.dp),
                shape = RoundedCornerShape(20.dp),
            ) {
                Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    when {
                        !state.ready -> {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp)
                                Spacer(Modifier.width(10.dp))
                                Text(strings.aiConnecting, style = MaterialTheme.typography.bodyMedium)
                            }
                        }
                        state.running -> {
                            Text(strings.aiRunning, style = MaterialTheme.typography.titleMedium)
                            if (state.stage.isNotBlank()) {
                                Text(state.stage, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            LinearProgressIndicator(
                                progress = { state.progress / 100f },
                                modifier = Modifier.fillMaxWidth(),
                            )
                            if (state.total > 0) {
                                Text(
                                    "${state.done} / ${state.total}",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                        state.failed -> {
                            Text(strings.aiFailed, style = MaterialTheme.typography.titleMedium, color = MaterialTheme.colorScheme.error)
                        }
                        state.created.isNotEmpty() || (state.ready && !state.running && !state.failed && state.error.isEmpty()) -> {
                            if (state.created.isNotEmpty()) {
                                Text(strings.aiDone, style = MaterialTheme.typography.titleMedium)
                            } else {
                                Text(strings.aiIdle, style = MaterialTheme.typography.titleMedium)
                            }
                        }
                    }

                    if (state.error.isNotBlank()) {
                        Text(state.error, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
                    }

                    Button(
                        onClick = { vm.runPlaylists() },
                        enabled = !state.running,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(if (state.running) strings.aiRunningButton else strings.aiRunPlaylists)
                    }
                }
            }
        }

        if (state.created.isNotEmpty()) {
            item {
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 16.dp, vertical = 8.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text(strings.aiCreatedPlaylists, style = MaterialTheme.typography.titleMedium)
                    state.created.forEach { p ->
                        Card(shape = RoundedCornerShape(16.dp)) {
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .padding(horizontal = 16.dp, vertical = 4.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Column(Modifier.weight(1f).padding(vertical = 10.dp)) {
                                    Text(p.name, style = MaterialTheme.typography.titleSmall)
                                    Text(
                                        strings.aiSongCount(p.songs),
                                        style = MaterialTheme.typography.bodySmall,
                                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                                    )
                                }
                                IconButton(onClick = { vm.playCreated(p.name) }) {
                                    Icon(Icons.Rounded.PlayArrow, contentDescription = strings.commonPlay)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
