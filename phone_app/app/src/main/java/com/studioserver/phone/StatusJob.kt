package com.studioserver.phone

import android.app.job.JobParameters
import android.app.job.JobService

/** Runs about every 15 minutes: asks Studio how the videos are doing and notifies about changes. */
class StatusJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        Studio.link(this) ?: return false
        Thread {
            try {
                Studio.check(this, Studio.reach(this).second)
            } catch (_: Exception) {
                // PC off, Studio closed or no address reachable from this network: try again next time
            }
            jobFinished(params, false)
        }.start()
        return true
    }

    override fun onStopJob(params: JobParameters) = true
}
