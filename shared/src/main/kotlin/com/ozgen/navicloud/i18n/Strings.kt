package com.ozgen.navicloud.i18n

import java.util.Locale

// NOT: `interface Strings` + `EnStrings` + `TrStrings` artık ELLE yazılmaz —
// src/main/i18n/{keys,en,tr}.json'dan `genI18n` Gradle task'ı GeneratedStrings.kt
// olarak üretir. Yeni metin = JSON düzenle. Burada yalnız dil seçimi mantığı kalır.

/**
 * Uygulama dili. SYSTEM → JVM varsayılan locale'ine göre TR/DE/EN çözülür.
 * Ayarlardan elle TURKISH/ENGLISH/GERMAN seçilebilir.
 */
enum class AppLanguage { SYSTEM, RUSSIAN, TURKISH, ENGLISH, GERMAN }

fun AppLanguage.resolved(): AppLanguage = when (this) {
    AppLanguage.SYSTEM -> when (Locale.getDefault().language) {
        "ru" -> AppLanguage.RUSSIAN
        "tr" -> AppLanguage.TURKISH
        "de" -> AppLanguage.GERMAN
        else -> AppLanguage.ENGLISH
    }
    else -> this
}

fun stringsFor(language: AppLanguage): Strings = when (language.resolved()) {
    AppLanguage.RUSSIAN -> RuStrings
    AppLanguage.TURKISH -> TrStrings
    AppLanguage.GERMAN -> DeStrings
    else -> EnStrings
}

fun appLanguageOf(name: String?): AppLanguage =
    runCatching { AppLanguage.valueOf(name ?: "") }.getOrDefault(AppLanguage.SYSTEM)

object I18n {
    @Volatile
    var language: AppLanguage = AppLanguage.SYSTEM
    val strings: Strings get() = stringsFor(language)
}
