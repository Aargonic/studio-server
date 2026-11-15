package com.studioserver.phone

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import com.google.mlkit.vision.barcode.common.Barcode
import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning

/**
 * Shows Studio's phone page (the same view-only page as in the phone's browser).
 * First time: scan the QR code under the Phone pill in Studio on the PC.
 */
class MainActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private var web: WebView? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val tapped = tappedLink(intent)
        val link = Studio.link(this)
        if (tapped != null) connect(tapped)
        else if (link == null) showSetup(null) else open(true)
    }

    /** "Open in the Studio app" on the phone page arrives here while the app is already open. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        tappedLink(intent)?.let { web = null; connect(it) }
    }

    /** The Studio link inside a studioserver://connect?u=... tap (null for a normal start). */
    private fun tappedLink(intent: Intent?): String? {
        val data = intent?.data ?: return null
        if (data.scheme != "studioserver" || data.host != "connect") return null
        return runCatching { data.getQueryParameter("u") }.getOrNull()?.takeIf { it.isNotBlank() }
    }

    override fun onResume() {
        super.onResume()
        web?.reload()
    }

    @Deprecated("Back closes the app; the page has no history of its own")
    override fun onBackPressed() {
        val w = web
        if (w != null && w.canGoBack()) w.goBack() else super.onBackPressed()
    }

    // ---------------------------------------------------------------- page --

    /** Finds which of the PC's addresses works on the network the phone is on now, then shows the page. */
    private fun open(mayRetry: Boolean) {
        val saved = Studio.link(this) ?: return showSetup(null)
        web = null
        val box = column()
        box.addView(title("Connecting…"))
        box.addView(text("Looking for your PC"))
        setContentView(scroll(box))
        Thread {
            val found = runCatching { Studio.reach(this) }.getOrNull()
            main.post {
                if (isFinishing || isDestroyed) return@post
                if (found == null) showOffline(saved) else {
                    Thread { runCatching { Studio.check(this, found.second) } }.start()
                    showStudio(found.first, mayRetry)
                }
            }
        }.start()
    }

    private fun showStudio(link: Studio.Link, mayRetry: Boolean = false) {
        val w = WebView(this)
        w.setBackgroundColor(SHELL)
        w.settings.javaScriptEnabled = true
        w.settings.domStorageEnabled = true
        // the page reads the version from here, and offers an update when the PC has a newer app
        val version = runCatching { packageManager.getPackageInfo(packageName, 0).versionName }.getOrNull() ?: "1.0"
        w.settings.userAgentString = w.settings.userAgentString + " StudioServerApp/" + version
        w.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val url = request.url
                if (url.scheme == "studioapp") {
                    showSettings(); return true
                }
                // the app's own update file and anything that isn't Studio open in the browser
                if (url.path == "/app.apk" || !url.toString().startsWith(link.base)) {
                    startActivity(Intent(Intent.ACTION_VIEW, url)); return true
                }
                return false
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                // e.g. the phone moved from Wi-Fi to mobile data: look for an address that works there
                if (request.isForMainFrame) { if (mayRetry) open(false) else showOffline(link) }
            }
        }
        web = w
        setContentView(w)
        w.loadUrl(link.page)
        Studio.schedule(this)
        askForNotifications()
    }

    private fun showOffline(link: Studio.Link) {
        web = null
        val box = column()
        box.addView(title("Can't reach Studio"))
        box.addView(text("Make sure Studio Server is open on your PC and this phone has internet. Away from home " +
                "it only works if \"Reach from anywhere\" is switched on under the Phone pill in Studio, and the " +
                "app has connected at least once since then."))
        box.addView(button("Try again", true) { open(true) })
        box.addView(button("Scan a new QR code", false) { scan() })
        setContentView(scroll(box))
    }

    private fun showSettings() {
        val notify = Studio.notifyOn(this)
        AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle("Studio app")
            .setItems(arrayOf(
                if (notify) "Notifications: on (tap to turn off)" else "Notifications: off (tap to turn on)",
                "Scan a new QR code",
                "Forget this PC",
            )) { _, which ->
                when (which) {
                    0 -> { Studio.setNotify(this, !notify); if (!notify) askForNotifications() }
                    1 -> scan()
                    2 -> { Studio.saveLink(this, null); Studio.schedule(this); web = null; showSetup(null) }
                }
            }
            .setNegativeButton("Close", null)
            .show()
    }

    // --------------------------------------------------------------- setup --

    private fun showSetup(message: String?) {
        web = null
        val box = column()
        box.addView(title("Studio"))
        box.addView(text("Check your videos from your phone, and get a notification when one is ready."))
        box.addView(text("On your PC, open Studio Server and click the Phone pill at the top right. " +
                "Then scan the QR code it shows."))
        box.addView(text("Easiest: scan the code with your phone's camera. On the page that opens, " +
                "tap \"Open in the Studio app\"."))
        box.addView(button("Scan the QR code here", true) { scan() })
        box.addView(text("Or paste the link shown under the code:"))
        val input = EditText(this).apply {
            hint = "http://192.168.…:7881/?k=…  or  https://…ts.net/?k=…"
            setHintTextColor(Color.parseColor("#6F6B9E"))
            setTextColor(Color.WHITE)
            inputType = InputType.TYPE_TEXT_VARIATION_URI
            setSingleLine()
        }
        box.addView(input)
        box.addView(button("Connect", false) { connect(input.text.toString()) })
        if (message != null) box.addView(text(message).apply { setTextColor(Color.parseColor("#FFC2C9")) })
        setContentView(scroll(box))
    }

    private fun scan() {
        val options = GmsBarcodeScannerOptions.Builder().setBarcodeFormats(Barcode.FORMAT_QR_CODE).build()
        GmsBarcodeScanning.getClient(this, options).startScan()
            .addOnSuccessListener { connect(it.rawValue ?: "") }
            .addOnFailureListener { showSetup("The scanner couldn't start (${it.message}). Paste the link instead.") }
    }

    /** Checks the link really reaches Studio before saving it. */
    private fun connect(text: String) {
        val link = Studio.parse(text)
        if (link == null) {
            showSetup("That isn't a Studio phone link. It looks like http://192.168.1.20:7881/?k=…")
            return
        }
        val box = column()
        box.addView(title("Connecting…"))
        box.addView(text(link.base))
        setContentView(scroll(box))
        Thread {
            val error = try {
                Studio.fetch(link); null
            } catch (e: Exception) {
                e.message ?: e.toString()
            }
            main.post {
                if (error == null) {
                    Studio.saveLink(this, link)
                    Thread {
                        runCatching { val data = Studio.fetch(link); Studio.remember(this, link, data); Studio.check(this, data) }
                    }.start()
                    showStudio(link, true)
                } else if (Studio.link(this) != null && Studio.link(this)?.base != link.base) {
                    // a tapped link that doesn't work must not lose the PC that does
                    showOffline(Studio.link(this)!!)
                } else {
                    showSetup("Couldn't reach Studio at ${link.base} ($error). Is Studio Server open? A link that " +
                            "starts with http://192… only works on the same Wi-Fi as the PC. If the code is old, " +
                            "make a new one with New link.")
                }
            }
        }.start()
    }

    private fun askForNotifications() {
        if (Build.VERSION.SDK_INT >= 33 && Studio.notifyOn(this) &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }
    }

    // ------------------------------------------------------------- widgets --

    private fun dp(v: Int) = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), resources.displayMetrics).toInt()

    private fun column() = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(24), dp(48), dp(24), dp(24))
    }

    private fun scroll(v: View) = ScrollView(this).apply { setBackgroundColor(SHELL); addView(v) }

    private fun title(t: String) = TextView(this).apply {
        text = t; setTextColor(Color.WHITE); setTextSize(TypedValue.COMPLEX_UNIT_SP, 26f)
        setPadding(0, 0, 0, dp(12))
    }

    private fun text(t: String) = TextView(this).apply {
        text = t; setTextColor(Color.parseColor("#C9C5F0")); setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
        setPadding(0, dp(8), 0, dp(8)); setLineSpacing(0f, 1.2f)
    }

    private fun button(t: String, primary: Boolean, onClick: () -> Unit) = Button(this).apply {
        text = t; isAllCaps = false; setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
        setTextColor(Color.WHITE)
        background = GradientDrawable().apply {
            cornerRadius = dp(28).toFloat()
            setColor(if (primary) Color.parseColor("#6C4DF2") else Color.parseColor("#312C5C"))
        }
        layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(52)).apply {
            topMargin = dp(12); bottomMargin = dp(4)
        }
        gravity = Gravity.CENTER
        setOnClickListener { onClick() }
    }

    companion object {
        private val SHELL = Color.parseColor("#221E41")
    }
}
