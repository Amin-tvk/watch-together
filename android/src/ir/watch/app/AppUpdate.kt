package ir.watch.app

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import org.json.JSONObject
import java.io.File
import java.net.URL
import java.security.MessageDigest
import javax.net.ssl.HttpsURLConnection
import kotlin.concurrent.thread

class AppUpdate(private val activity: Activity, root: FrameLayout) {
    private val banner = LinearLayout(activity)
    private val title = TextView(activity)
    private val detail = TextView(activity)
    private val action = Button(activity)
    private var update: JSONObject? = null
    private var apkFile: File? = null
    private var busy = false
    private var waitingForInstallPermission = false

    init {
        banner.orientation = LinearLayout.VERTICAL
        banner.setBackgroundColor(Color.parseColor("#19191F"))
        banner.setPadding(36, 28, 36, 28)
        banner.visibility = View.GONE
        title.setTextColor(Color.WHITE)
        title.textSize = 16f
        detail.setTextColor(Color.parseColor("#C8C4CC"))
        detail.textSize = 13f
        detail.setPadding(0, 8, 0, 16)
        action.setOnClickListener { onAction() }
        banner.addView(title)
        banner.addView(detail)
        banner.addView(action)
        root.addView(
            banner,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.WRAP_CONTENT,
                Gravity.TOP
            )
        )
    }

    fun start() {
        val home = ServerUrl.get(activity)
        if (home.isEmpty()) return
        thread {
            try {
                val json = JSONObject(read(home + "app-update.json"))
                val remote = json.getInt("versionCode")
                if (remote > installedCode()) {
                    val apk = json.getString("apk").let { if (it.startsWith("/")) home.trimEnd('/') + it else it }
                    val sha = json.getString("sha256").lowercase()
                    if (!apk.startsWith(home) || !sha.matches(Regex("[0-9a-f]{64}"))) return@thread
                    json.put("apk", apk)
                    activity.runOnUiThread { show(json) }
                }
            } catch (_: Exception) {
            }
        }
    }

    fun onResume() {
        if (waitingForInstallPermission) install()
    }

    private fun show(json: JSONObject) {
        update = json
        title.text = "Update available"
        detail.text = "Watch ${json.optString("versionName")} is ready. Download it here, then install."
        action.text = "Download"
        action.isEnabled = true
        banner.visibility = View.VISIBLE
    }

    private fun onAction() {
        if (busy) return
        if (apkFile?.isFile == true) install() else download()
    }

    private fun download() {
        val json = update ?: return
        busy = true
        action.isEnabled = false
        action.text = "Downloading"
        detail.text = "Downloading the update…"
        thread {
            try {
                val file = File(File(activity.cacheDir, "updates").apply { mkdirs() }, "watch.apk")
                val connection = URL(json.getString("apk")).openConnection() as java.net.HttpURLConnection
                connection.connectTimeout = 15000
                connection.readTimeout = 30000
                val total = connection.contentLength
                connection.inputStream.use { input ->
                    file.outputStream().use { output ->
                        val buffer = ByteArray(8192)
                        var copied = 0
                        while (true) {
                            val read = input.read(buffer)
                            if (read < 0) break
                            output.write(buffer, 0, read)
                            copied += read
                            if (total > 0) {
                                val percent = (copied * 100L / total).toInt()
                                activity.runOnUiThread { detail.text = "Downloading… $percent%" }
                            }
                        }
                    }
                }
                val digest = sha256(file)
                if (digest != json.getString("sha256").lowercase()) {
                    file.delete()
                    throw IllegalStateException("checksum")
                }
                apkFile = file
                activity.runOnUiThread {
                    busy = false
                    detail.text = "Download finished. Install the update to continue."
                    action.text = "Install"
                    action.isEnabled = true
                }
            } catch (_: Exception) {
                activity.runOnUiThread {
                    busy = false
                    detail.text = "The update could not be downloaded. Try again."
                    action.text = "Download"
                    action.isEnabled = true
                }
            }
        }
    }

    private fun install() {
        val file = apkFile ?: return
        if (!file.isFile) return
        if (Build.VERSION.SDK_INT >= 26 && !activity.packageManager.canRequestPackageInstalls()) {
            waitingForInstallPermission = true
            activity.startActivity(
                Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${activity.packageName}"))
            )
            return
        }
        waitingForInstallPermission = false
        val uri = Uri.parse("content://ir.watch.app.apk/watch.apk")
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, "application/vnd.android.package-archive")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        activity.startActivity(intent)
    }

    private fun installedCode(): Long {
        val info = activity.packageManager.getPackageInfo(activity.packageName, 0)
        return if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else info.versionCode.toLong()
    }

    private fun read(url: String): String {
        val connection = URL(url).openConnection() as java.net.HttpURLConnection
        connection.connectTimeout = 12000
        connection.readTimeout = 12000
        return connection.inputStream.bufferedReader().use { it.readText() }
    }

    private fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { input ->
            val buffer = ByteArray(8192)
            while (true) {
                val read = input.read(buffer)
                if (read < 0) break
                digest.update(buffer, 0, read)
            }
        }
        return digest.digest().joinToString("") { byte -> "%02x".format(byte) }
    }
}
