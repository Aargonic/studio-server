package com.studioserver.phone

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.Callable
import java.util.concurrent.Executors

/** The saved link to Studio on the PC, the status check and the notifications. */
object Studio {
    private const val PREFS = "studio"
    private const val CHANNEL = "videos"
    private const val JOB_ID = 1

    /** A link from Studio's QR code: http://<pc>:7881/?k=<key> */
    data class Link(val base: String, val key: String) {
        val page get() = "$base/?k=$key"
        val status get() = "$base/api/status?k=$key"
    }

    fun parse(text: String?): Link? {
        val uri = Uri.parse(text?.trim() ?: return null)
        if (uri.scheme != "http" && uri.scheme != "https") return null
        val host = uri.host ?: return null
        val key = uri.getQueryParameter("k")?.takeIf { it.length >= 20 } ?: return null
        val port = if (uri.port > 0) ":${uri.port}" else ""
        return Link("${uri.scheme}://$host$port", key)
    }

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun link(ctx: Context): Link? = parse(prefs(ctx).getString("link", null))

    fun saveLink(ctx: Context, link: Link?) {
        prefs(ctx).edit().putString("link", link?.page).remove("seen").remove("bases").apply()
    }

    /** Every address of the PC this app has been told about (home Wi-Fi, away from home). */
    fun bases(ctx: Context): List<String> {
        val arr = runCatching { JSONArray(prefs(ctx).getString("bases", "[]")) }.getOrNull() ?: return emptyList()
        return (0 until arr.length()).map { arr.optString(it) }.filter { it.startsWith("http") }
    }

    /** Keeps the address that just answered, and the list of addresses Studio says it has. */
    fun remember(ctx: Context, link: Link, data: JSONObject) {
        val told = data.optJSONArray("links")
        val list = if (told != null && told.length() > 0)
            (0 until told.length()).map { told.optString(it) }.filter { it.startsWith("http") }
        else bases(ctx)
        val all = (listOf(link.base) + list).distinct()
        prefs(ctx).edit().putString("link", link.page).putString("bases", JSONArray(all).toString()).apply()
    }

    /**
     * Finds an address that answers right now: asks all of them at once and takes the first
     * (home Wi-Fi wins at home because it is quicker). Background thread only; throws if none answers.
     */
    fun reach(ctx: Context): Pair<Link, JSONObject> {
        val cur = link(ctx) ?: throw IllegalStateException("Not connected to a PC yet")
        val all = (listOf(cur.base) + bases(ctx)).distinct()
        val pool = Executors.newFixedThreadPool(all.size)
        try {
            val found = pool.invokeAny(all.map { base ->
                Callable { val l = Link(base, cur.key); l to fetch(l) }
            })
            remember(ctx, found.first, found.second)
            return found
        } catch (e: java.util.concurrent.ExecutionException) {
            throw (e.cause as? Exception) ?: e
        } finally {
            pool.shutdownNow()
        }
    }

    fun notifyOn(ctx: Context) = prefs(ctx).getBoolean("notify", true)

    fun setNotify(ctx: Context, on: Boolean) {
        prefs(ctx).edit().putBoolean("notify", on).apply()
        schedule(ctx)
    }

    /** Reads Studio's status. Runs on a background thread; throws if the PC can't be reached. */
    fun fetch(link: Link): JSONObject {
        val conn = URL(link.status).openConnection() as HttpURLConnection
        conn.connectTimeout = 8000
        conn.readTimeout = 15000
        try {
            if (conn.responseCode != 200) throw IllegalStateException("Studio answered ${conn.responseCode}")
            return JSONObject(conn.inputStream.bufferedReader().readText())
        } finally {
            conn.disconnect()
        }
    }

    // ------------------------------------------------------- notifications --

    /** Check every 15 minutes (Android's shortest repeat), only when there's a network. */
    fun schedule(ctx: Context) {
        val js = ctx.getSystemService(JobScheduler::class.java)
        if (!notifyOn(ctx) || link(ctx) == null) {
            js.cancel(JOB_ID)
            return
        }
        if (js.getPendingJob(JOB_ID) != null) return
        js.schedule(JobInfo.Builder(JOB_ID, ComponentName(ctx, StatusJob::class.java))
            .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
            .setPeriodic(15 * 60 * 1000L)
            .setPersisted(true)
            .build())
    }

    /** Compares the queue with the last check and notifies about videos that finished, failed or started. */
    fun check(ctx: Context, data: JSONObject) {
        val p = prefs(ctx)
        val seen = JSONObject(p.getString("seen", "{}") ?: "{}")
        val now = JSONObject()
        val queue = data.optJSONArray("queue")
        for (i in 0 until (queue?.length() ?: 0)) {
            val it = queue!!.getJSONObject(i)
            val id = "q:" + it.optString("id")
            val state = it.optString("state")
            val title = it.optString("title", "Your video")
            now.put(id, state)
            val before = seen.optString(id, "")
            if (before.isEmpty() || before == state) continue
            when (state) {
                "done" -> notify(ctx, id, "Video ready", title)
                "failed" -> notify(ctx, id, "Video failed", "$title: ${it.optString("detail")}")
                "review" -> notify(ctx, id, "Storyboard ready",
                    "$title: the pictures are drawn. Look at them in Studio on your PC and approve - " +
                        "nothing is animated until you do.")
                "running" -> if (before in listOf("new", "sending", "queued")) {
                    val gpus = it.optInt("gpus", 1)
                    notify(ctx, id, if (gpus > 1) "On the GPUs" else "On the GPU",
                        "$title has started on the cluster" + (if (gpus > 1) ", shared between $gpus GPUs" else "") +
                            readyAround(it.optDouble("eta", 0.0)))
                }
            }
        }
        val jobs = data.optJSONArray("jobs")
        for (i in 0 until (jobs?.length() ?: 0)) {
            val it = jobs!!.getJSONObject(i)
            val id = "j:" + it.optString("id")
            val state = it.optString("status")
            now.put(id, state)
            val before = seen.optString(id, "")
            if (before != "running") continue
            val title = it.optString("title", "Your video")
            if (state == "done") notify(ctx, id, "Video ready", title)
            if (state == "error") notify(ctx, id, "Video failed", "$title: ${it.optString("error")}")
        }
        p.edit().putString("seen", now.toString()).apply()
    }

    /** ". Ready around 14:35" once Studio has an estimate (empty before that). */
    private fun readyAround(eta: Double): String {
        if (eta.isNaN() || eta <= 0) return ""
        val at = java.util.Date((eta * 1000).toLong())
        return ". Ready around " + java.text.SimpleDateFormat("HH:mm", java.util.Locale.getDefault()).format(at)
    }

    private fun notify(ctx: Context, id: String, title: String, text: String) {
        if (!notifyOn(ctx)) return
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Video progress", NotificationManager.IMPORTANCE_DEFAULT))
        val open = PendingIntent.getActivity(ctx, 0, Intent(ctx, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), PendingIntent.FLAG_IMMUTABLE)
        val n = android.app.Notification.Builder(ctx, CHANNEL)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle(title)
            .setContentText(text)
            .setStyle(android.app.Notification.BigTextStyle().bigText(text))
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
        try {
            nm.notify(id.hashCode(), n)
        } catch (_: SecurityException) {
            // notifications not allowed on this phone
        }
    }
}
