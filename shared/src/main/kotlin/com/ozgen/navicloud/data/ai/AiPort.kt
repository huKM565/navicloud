package com.ozgen.navicloud.data.ai

import com.ozgen.navicloud.core.model.Lyrics
import com.ozgen.navicloud.core.model.LyricsLine
import com.ozgen.navicloud.core.network.LrcLibClient
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Query
import java.util.concurrent.TimeUnit

const val DEFAULT_AI_BASE_URL = "http://192.168.31.82:4534/"

@Serializable
data class AiHealthDto(
    val status: String = "",
    val llm_model: String = "",
    val whisper_ok: Boolean = false,
    val music_files: Int = 0,
)

@Serializable
data class AiPlaylistDto(
    val id: String? = null,
    val name: String? = null,
    val songs: Int = 0,
    val description: String = "",
)

@Serializable
data class AiPlaylistListDto(
    val playlists: List<AiPlaylistDto> = emptyList(),
)

@Serializable
data class AiStatusDto(
    val id: String = "",
    val kind: String = "",
    val status: String = "idle",
    val stage: String = "",
    val progress: Int = 0,
    val done: Int = 0,
    val total: Int = 0,
    val error: String = "",
    val scan_id: String = "",
    val summary: String = "",
    val playlists_created: List<AiPlaylistDto> = emptyList(),
)

@Serializable
data class AiRunAck(
    val status: String = "",
    val job_id: String = "",
    val error: String? = null,
)

@Serializable
data class AiLyricsDto(
    val lyrics: String = "",
    val source: String = "",
    val synced: Boolean = false,
)

@Serializable
data class AiAuthReq(
    val u: String,
    val p: String,
)

@Serializable
data class AiAutoPlaylistReq(
    val u: String,
    val p: String,
    val max_playlists: Int = 12,
)

@Serializable
data class AiFixAllReq(
    val u: String,
    val p: String,
    val fix_tags: Boolean = true,
    val fix_lyrics: Boolean = true,
    val only_needed: Boolean = true,
    val use_whisper: Boolean = true,
    val lyrics_limit: Int = 0,
)

@Serializable
data class AiPromptPlaylistReq(
    val u: String,
    val p: String,
    val prompt: String,
    val name: String = "",
    val max_songs: Int = 35,
)

@Serializable
data class AiImprovePlaylistReq(
    val u: String,
    val p: String,
    val playlist_id: String,
    val instruction: String = "",
)

@Serializable
data class AiVibeQueueReq(
    val u: String,
    val p: String,
    val prompt: String,
    val count: Int = 20,
)

@Serializable
data class AiVibeQueueDto(
    val title: String = "",
    val song_ids: List<String> = emptyList(),
)

@Serializable
data class AiTagScanReq(
    val u: String,
    val p: String,
    val only_needed: Boolean = true,
    val limit: Int = 0,
)

@Serializable
data class AiTagProposalDto(
    val rel_path: String = "",
    val filename: String = "",
    val old_title: String = "",
    val old_artist: String = "",
    val old_album: String = "",
    val old_year: String = "",
    val old_genre: String = "",
    val has_cover: Boolean = false,
    val new_title: String = "",
    val new_artist: String = "",
    val new_album: String = "",
    val new_year: String = "",
    val new_genre: String = "",
    val cover_url: String = "",
    val changed_fields: List<String> = emptyList(),
)

@Serializable
data class AiTagScanResultDto(
    val scan_id: String = "",
    val items: List<AiTagProposalDto> = emptyList(),
)

@Serializable
data class AiTagApplyReq(
    val u: String,
    val p: String,
    val scan_id: String,
    val files: List<String>,
)

@Serializable
data class AiLyricsBatchReq(
    val u: String,
    val p: String,
    val only_missing: Boolean = true,
    val use_whisper: Boolean = true,
    val limit: Int = 30,
)

@Serializable
data class AiDownloadSearchReq(
    val u: String,
    val p: String,
    val query: String,
    val limit: Int = 5,
)

@Serializable
data class AiYoutubeItemDto(
    val id: String = "",
    val title: String = "",
    val channel: String = "",
    val duration: Int = 0,
    val url: String = "",
)

@Serializable
data class AiDownloadSearchResultDto(
    val items: List<AiYoutubeItemDto> = emptyList(),
)

@Serializable
data class AiDownloadFetchReq(
    val u: String,
    val p: String,
    val url: String,
)

@Serializable
data class AiDupFileDto(
    val rel_path: String = "",
    val bitrate: Int = 0,
    val size: Long = 0,
    val duration: Double = 0.0,
    val title: String = "",
    val artist: String = "",
)

@Serializable
data class AiDupGroupDto(
    val keep: AiDupFileDto = AiDupFileDto(),
    val remove: List<AiDupFileDto> = emptyList(),
)

@Serializable
data class AiDupScanResultDto(
    val scan_id: String = "",
    val groups: List<AiDupGroupDto> = emptyList(),
)

@Serializable
data class AiDupApplyReq(
    val u: String,
    val p: String,
    val scan_id: String,
    val files: List<String>,
)

interface AiApi {
    @GET("health")
    suspend fun health(): AiHealthDto

    @GET("status")
    suspend fun status(): AiStatusDto

    @POST("run")
    suspend fun runPlaylists(
        @Query("u") user: String,
        @Query("p") pass: String,
    ): AiRunAck

    @GET("lyrics_one")
    suspend fun lyricsOne(
        @Query("artist") artist: String,
        @Query("title") title: String,
        @Query("u") user: String,
        @Query("p") pass: String,
    ): AiLyricsDto

    @POST("api/playlists/list")
    suspend fun listPlaylists(@Body body: AiAuthReq): AiPlaylistListDto

    @POST("api/playlists/auto")
    suspend fun autoPlaylists(@Body body: AiAutoPlaylistReq): AiRunAck

    @POST("api/playlists/prompt")
    suspend fun promptPlaylist(@Body body: AiPromptPlaylistReq): AiRunAck

    @POST("api/playlists/improve")
    suspend fun improvePlaylist(@Body body: AiImprovePlaylistReq): AiRunAck

    @POST("api/queue/vibe")
    suspend fun vibeQueue(@Body body: AiVibeQueueReq): AiVibeQueueDto

    @POST("api/library/fix_all")
    suspend fun fixAllLibrary(@Body body: AiFixAllReq): AiRunAck

    @POST("api/tags/scan")
    suspend fun scanTags(@Body body: AiTagScanReq): AiRunAck

    @GET("api/tags/scan/{scanId}")
    suspend fun getTagScan(
        @Path("scanId") scanId: String,
        @Query("u") user: String,
        @Query("p") pass: String,
    ): AiTagScanResultDto

    @POST("api/tags/apply")
    suspend fun applyTags(@Body body: AiTagApplyReq): AiRunAck

    @POST("api/lyrics/batch")
    suspend fun batchLyrics(@Body body: AiLyricsBatchReq): AiRunAck

    @POST("api/download/search")
    suspend fun searchDownload(@Body body: AiDownloadSearchReq): AiDownloadSearchResultDto

    @POST("api/download/fetch")
    suspend fun fetchDownload(@Body body: AiDownloadFetchReq): AiRunAck

    @POST("api/duplicates/scan")
    suspend fun scanDuplicates(@Body body: AiAuthReq): AiRunAck

    @GET("api/duplicates/scan/{scanId}")
    suspend fun getDuplicateScan(
        @Path("scanId") scanId: String,
        @Query("u") user: String,
        @Query("p") pass: String,
    ): AiDupScanResultDto

    @POST("api/duplicates/apply")
    suspend fun applyDuplicates(@Body body: AiDupApplyReq): AiRunAck
}

interface AiPort {
    val baseUrl: String
    suspend fun health(): AiHealthDto
    suspend fun status(): AiStatusDto
    suspend fun runPlaylists(user: String, pass: String): AiRunAck
}

class AiRepository(
    baseOkHttp: OkHttpClient,
    private val json: Json,
    initialBaseUrl: String = DEFAULT_AI_BASE_URL,
) : AiPort {
    private val aiHttp: OkHttpClient = baseOkHttp.newBuilder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var currentBaseUrl: String = normalizeBase(initialBaseUrl)

    @Volatile
    private var customOverride: Boolean = false

    @Volatile
    private var api: AiApi = buildApi(currentBaseUrl)

    override val baseUrl: String get() = currentBaseUrl

    val apiRef: AiApi get() = api

    private fun normalizeBase(url: String): String {
        val trimmed = url.trim().trimEnd('/')
        val withScheme = if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
            trimmed
        } else {
            "http://$trimmed"
        }
        return "$withScheme/"
    }

    private fun buildApi(url: String): AiApi = Retrofit.Builder()
        .baseUrl(url)
        .client(aiHttp)
        .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
        .build()
        .create(AiApi::class.java)

    fun syncWithNavidromeUrl(navidromeUrl: String?) {
        if (customOverride || navidromeUrl.isNullOrBlank()) return
        val parsed = navidromeUrl.trim().toHttpUrlOrNull() ?: return
        if (parsed.port == 4533) {
            val derived = normalizeBase("${parsed.scheme}://${parsed.host}:4534")
            if (derived != currentBaseUrl) {
                currentBaseUrl = derived
                api = buildApi(derived)
            }
        }
    }

    fun setCustomBaseUrl(url: String) {
        val clean = url.trim()
        if (clean.isBlank()) {
            customOverride = false
            currentBaseUrl = normalizeBase(DEFAULT_AI_BASE_URL)
            api = buildApi(currentBaseUrl)
            return
        }
        customOverride = true
        currentBaseUrl = normalizeBase(clean)
        api = buildApi(currentBaseUrl)
    }

    override suspend fun health(): AiHealthDto = api.health()
    override suspend fun status(): AiStatusDto = api.status()
    override suspend fun runPlaylists(user: String, pass: String): AiRunAck = api.runPlaylists(user, pass)

    suspend fun listPlaylists(user: String, pass: String): List<AiPlaylistDto> =
        api.listPlaylists(AiAuthReq(user, pass)).playlists

    suspend fun autoPlaylists(user: String, pass: String, maxPlaylists: Int = 12): AiRunAck =
        api.autoPlaylists(AiAutoPlaylistReq(user, pass, maxPlaylists))

    suspend fun fixAllLibrary(
        user: String,
        pass: String,
        fixTags: Boolean,
        fixLyrics: Boolean,
        onlyNeeded: Boolean,
        useWhisper: Boolean,
        lyricsLimit: Int,
    ): AiRunAck = api.fixAllLibrary(AiFixAllReq(user, pass, fixTags, fixLyrics, onlyNeeded, useWhisper, lyricsLimit))

    suspend fun promptPlaylist(user: String, pass: String, prompt: String, name: String = ""): AiRunAck =
        api.promptPlaylist(AiPromptPlaylistReq(user, pass, prompt, name))

    suspend fun improvePlaylist(user: String, pass: String, playlistId: String, instruction: String): AiRunAck =
        api.improvePlaylist(AiImprovePlaylistReq(user, pass, playlistId, instruction))

    suspend fun vibeQueue(user: String, pass: String, prompt: String, count: Int = 20): AiVibeQueueDto =
        api.vibeQueue(AiVibeQueueReq(user, pass, prompt, count))

    suspend fun scanTags(user: String, pass: String, onlyNeeded: Boolean = true): AiRunAck =
        api.scanTags(AiTagScanReq(user, pass, onlyNeeded))

    suspend fun getTagScan(scanId: String, user: String, pass: String): AiTagScanResultDto =
        api.getTagScan(scanId, user, pass)

    suspend fun applyTags(user: String, pass: String, scanId: String, files: List<String>): AiRunAck =
        api.applyTags(AiTagApplyReq(user, pass, scanId, files))

    suspend fun batchLyrics(user: String, pass: String, onlyMissing: Boolean, useWhisper: Boolean, limit: Int): AiRunAck =
        api.batchLyrics(AiLyricsBatchReq(user, pass, onlyMissing, useWhisper, limit))

    suspend fun searchDownload(user: String, pass: String, query: String): List<AiYoutubeItemDto> =
        api.searchDownload(AiDownloadSearchReq(user, pass, query)).items

    suspend fun fetchDownload(user: String, pass: String, url: String): AiRunAck =
        api.fetchDownload(AiDownloadFetchReq(user, pass, url))

    suspend fun scanDuplicates(user: String, pass: String): AiRunAck =
        api.scanDuplicates(AiAuthReq(user, pass))

    suspend fun getDuplicateScan(scanId: String, user: String, pass: String): AiDupScanResultDto =
        api.getDuplicateScan(scanId, user, pass)

    suspend fun applyDuplicates(user: String, pass: String, scanId: String, files: List<String>): AiRunAck =
        api.applyDuplicates(AiDupApplyReq(user, pass, scanId, files))

    suspend fun lyrics(artist: String, title: String, user: String, pass: String): Lyrics? {
        val dto = api.lyricsOne(artist, title, user, pass)
        if (dto.lyrics.isBlank()) return null
        if (dto.synced) {
            val parsed = LrcLibClient.parseLrc(dto.lyrics)
            if (parsed.isNotEmpty()) return Lyrics(synced = true, lines = parsed)
        }
        return Lyrics(
            synced = false,
            lines = dto.lyrics.lines().filter { it.isNotBlank() }.map { LyricsLine(null, it.trim()) },
        )
    }
}
