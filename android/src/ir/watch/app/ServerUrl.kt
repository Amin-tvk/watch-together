package ir.watch.app

import android.app.Activity
import android.content.Context

object ServerUrl {
    private const val PREFS = "watch"
    private const val KEY = "server"

    fun get(context: Context): String =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY, "")?.trim().orEmpty()

    fun save(context: Context, value: String) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY, value).apply()
    }

    fun normalize(raw: String): String? {
        val trimmed = raw.trim().trimEnd('/')
        if (trimmed.isEmpty()) return null
        val withScheme = if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) trimmed else "https://$trimmed"
        return if (withScheme.startsWith("http://") || withScheme.startsWith("https://")) "$withScheme/" else null
    }

    fun home(activity: Activity): String = get(activity)
}
