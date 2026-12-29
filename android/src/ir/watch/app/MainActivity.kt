package ir.watch.app

import android.Manifest
import android.app.Activity
import android.app.PictureInPictureParams
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.util.Rational
import android.view.WindowManager
import android.webkit.DownloadListener
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.RenderProcessGoneDetail
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView

class MainActivity : Activity() {
    private var webView: WebView? = null
    private lateinit var errorView: View
    private lateinit var appUpdate: AppUpdate
    private var fileCallback: ValueCallback<Array<Uri>>? = null
    private var pendingPermission: PermissionRequest? = null
    private var immersive = false
    private var watching = false
    private var keepWebView = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = Color.BLACK
        window.navigationBarColor = Color.BLACK

        val root = FrameLayout(this)
        root.setBackgroundColor(Color.BLACK)

        val view = WebView(this)
        view.setBackgroundColor(Color.BLACK)
        view.overScrollMode = View.OVER_SCROLL_NEVER
        view.isVerticalScrollBarEnabled = false
        view.isHorizontalScrollBarEnabled = false
        webView = view
        root.addView(
            view,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )

        errorView = errorView()
        errorView.visibility = View.GONE
        root.addView(
            errorView,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT
            )
        )
        setContentView(root)
        appUpdate = AppUpdate(this, root)

        val settings = view.settings
        settings.javaScriptEnabled = true
        settings.domStorageEnabled = true
        settings.databaseEnabled = true
        settings.mediaPlaybackRequiresUserGesture = false
        settings.loadWithOverviewMode = true
        settings.useWideViewPort = true
        settings.setSupportZoom(false)
        settings.builtInZoomControls = false
        settings.displayZoomControls = false
        settings.cacheMode = WebSettings.LOAD_DEFAULT
        if (Build.VERSION.SDK_INT >= 21) {
            settings.mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
        }

        view.addJavascriptInterface(object {
            @JavascriptInterface
            fun setLandscape(enabled: Boolean) {
                runOnUiThread {
                    immersive = enabled
                    requestedOrientation = if (enabled) {
                        ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
                    } else {
                        ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
                    }
                    applyImmersive()
                }
            }

            @JavascriptInterface
            fun setWatching(active: Boolean) {
                watching = active
            }
        }, "WatchApp")

        view.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView, url: String) {
                if (errorView.visibility != View.VISIBLE) view.visibility = View.VISIBLE
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) showError()
            }

            override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
                // A video decoder crash kills the WebView process. Reload instead of closing the app.
                webView?.destroy()
                webView = null
                recreate()
                return true
            }
        }

        view.setDownloadListener(DownloadListener { url, _, _, _, _ ->
            try {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            } catch (_: Exception) {
            }
        })

        view.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) {
                runOnUiThread {
                    if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                        request.grant(request.resources)
                    } else {
                        pendingPermission = request
                        requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), MIC_REQUEST)
                    }
                }
            }

            override fun onShowFileChooser(
                view: WebView,
                callback: ValueCallback<Array<Uri>>,
                params: FileChooserParams
            ): Boolean {
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                return try {
                    startActivityForResult(params.createIntent(), FILE_REQUEST)
                    true
                } catch (_: Exception) {
                    fileCallback = null
                    false
                }
            }
        }

        val home = ServerUrl.get(this)
        if (home.isEmpty()) {
            root.addView(serverSetup(root), FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        } else {
            appUpdate.start()
            view.loadUrl(startUrl(home))
        }
    }

    private fun serverSetup(root: FrameLayout): View {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.gravity = Gravity.CENTER
        box.setBackgroundColor(Color.BLACK)
        box.setPadding(48, 48, 48, 48)
        val title = TextView(this)
        title.text = "Watch server"
        title.setTextColor(Color.WHITE)
        title.textSize = 22f
        title.gravity = Gravity.CENTER
        val input = android.widget.EditText(this)
        input.hint = "https://watch.example.com"
        input.setTextColor(Color.WHITE)
        input.setHintTextColor(Color.parseColor("#B3B3B3"))
        input.setSingleLine()
        val open = Button(this)
        open.text = "Open"
        open.setOnClickListener {
            val url = ServerUrl.normalize(input.text.toString())
            if (url == null) return@setOnClickListener
            ServerUrl.save(this, url)
            root.removeView(box)
            appUpdate.start()
            webView?.loadUrl(url)
        }
        box.addView(title)
        box.addView(input)
        box.addView(open)
        return box
    }

    private fun errorView(): View {
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        box.gravity = Gravity.CENTER
        box.setBackgroundColor(Color.BLACK)
        box.setPadding(48, 48, 48, 48)
        val title = TextView(this)
        title.text = "Can't reach Watch"
        title.setTextColor(Color.WHITE)
        title.textSize = 22f
        title.gravity = Gravity.CENTER
        val detail = TextView(this)
        detail.text = "Check the connection and try again."
        detail.setTextColor(Color.parseColor("#B3B3B3"))
        detail.gravity = Gravity.CENTER
        detail.setPadding(0, 12, 0, 24)
        val retry = Button(this)
        retry.text = "Try again"
        retry.setOnClickListener {
            errorView.visibility = View.GONE
            webView?.visibility = View.VISIBLE
            webView?.loadUrl(ServerUrl.get(this))
        }
        box.addView(title)
        box.addView(detail)
        box.addView(retry)
        return box
    }

    private fun showError() {
        webView?.visibility = View.GONE
        errorView.visibility = View.VISIBLE
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<String>, grantResults: IntArray) {
        if (requestCode != MIC_REQUEST || pendingPermission == null) return
        if (grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
            pendingPermission?.grant(pendingPermission?.resources)
        } else {
            pendingPermission?.deny()
        }
        pendingPermission = null
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode != FILE_REQUEST || fileCallback == null) return
        val result = if (resultCode == RESULT_OK && data?.data != null) arrayOf(data.data!!) else null
        fileCallback?.onReceiveValue(result)
        fileCallback = null
    }

    private fun applyImmersive() {
        val decor = window.decorView
        if (immersive) {
            window.addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN)
            window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            if (Build.VERSION.SDK_INT >= 28) {
                val params = window.attributes
                params.layoutInDisplayCutoutMode =
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                window.attributes = params
            }
            decor.systemUiVisibility = (
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                    or View.SYSTEM_UI_FLAG_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                    or View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                    or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                )
        } else {
            window.clearFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN)
            window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            decor.systemUiVisibility = View.SYSTEM_UI_FLAG_VISIBLE
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus && immersive) applyImmersive()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        val view = webView
        if (view == null) {
            super.onBackPressed()
            return
        }
        view.evaluateJavascript(
            "(window.WatchNav && WatchNav.back && WatchNav.back()) ? '1' : '0'"
        ) { value ->
            if (value == null || !value.contains("1")) {
                super.onBackPressed()
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        val url = startUrl(ServerUrl.get(this))
        if (url.isNotEmpty()) webView?.loadUrl(url)
    }

    private fun startUrl(home: String): String {
        val raw = intent?.dataString ?: return home
        val cleaned = raw.replaceFirst("intent://", "https://").substringBefore("#Intent")
        val uri = Uri.parse(cleaned)
        if (uri.host != "watch.amintvk.ir") return home
        val path = uri.encodedPath?.ifEmpty { "/" } ?: "/"
        val query = uri.encodedQuery?.let { "?$it" } ?: ""
        val fragment = uri.encodedFragment?.let { "#$it" } ?: ""
        return "https://watch.amintvk.ir$path$query$fragment"
    }

    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        if (watching) enterPip()
    }

    override fun onPictureInPictureModeChanged(inPictureInPictureMode: Boolean, newConfig: Configuration) {
        super.onPictureInPictureModeChanged(inPictureInPictureMode, newConfig)
        keepWebView = inPictureInPictureMode
        val flag = if (inPictureInPictureMode) "true" else "false"
        webView?.evaluateJavascript("document.body.classList.toggle('pip-mode',$flag)", null)
        if (inPictureInPictureMode) webView?.onResume()
    }

    private fun enterPip() {
        if (Build.VERSION.SDK_INT < 26 || isInPictureInPictureMode) return
        keepWebView = true
        val params = PictureInPictureParams.Builder().setAspectRatio(Rational(16, 9)).build()
        if (!enterPictureInPictureMode(params)) keepWebView = false
    }

    override fun onPause() {
        if (!keepWebView) webView?.onPause()
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        keepWebView = Build.VERSION.SDK_INT >= 26 && isInPictureInPictureMode
        webView?.onResume()
        if (::appUpdate.isInitialized) appUpdate.onResume()
    }

    companion object {
        private const val FILE_REQUEST = 41
        private const val MIC_REQUEST = 42
    }
}
