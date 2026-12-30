package com.ozgen.navicloud.data.ai

import com.ozgen.navicloud.core.model.Lyrics
import com.ozgen.navicloud.core.model.LyricsLine
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Query

const val DEFAULT_AI_BASE_URL = "http://192.168.31.122:9200/"

@Serializable
data class AiPlaylistDto(
    val id: String? = null,
    val name: String? = null,
    val songs: Int = 0,
)

@Serializable
data class AiStatusDto(
    val status: String = "idle",
    val stage: String = "",
    val progress: Int = 0,
    val total: Int = 0,
    val done: Int = 0,
    val error: String = "",
    val playlists_created: List<AiPlaylistDto> = emptyList(),
)

@Serializable
data class AiRunAck(
    val status: String = "",
    val error: String? = null,
)

@Serializable
data class AiLyricsDto(
    val lyrics: String = "",
    val source: String = "",
    val synced: Boolean = false,
)

interface AiApi {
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
}

interface AiPort {
    val baseUrl: String
    suspend fun status(): AiStatusDto
    suspend fun runPlaylists(user: String, pass: String): AiRunAck
}

class AiRepository(
    baseOkHttp: OkHttpClient,
    json: Json,
    override val baseUrl: String = DEFAULT_AI_BASE_URL,
) : AiPort {
    private val api: AiApi = Retrofit.Builder()
        .baseUrl(baseUrl.trimEnd('/') + "/")
        .client(baseOkHttp)
        .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
        .build()
        .create(AiApi::class.java)

    val apiRef: AiApi get() = api

    override suspend fun status(): AiStatusDto = api.status()
    override suspend fun runPlaylists(user: String, pass: String): AiRunAck = api.runPlaylists(user, pass)

    suspend fun lyrics(artist: String, title: String, user: String, pass: String): Lyrics? {
        val dto = api.lyricsOne(artist, title, user, pass)
        if (dto.lyrics.isBlank()) return null
        return Lyrics(
            synced = false,
            lines = dto.lyrics.lines().filter { it.isNotBlank() }.map { LyricsLine(null, it.trim()) },
        )
    }
}
