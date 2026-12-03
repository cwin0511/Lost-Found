package tw.lostfound.shiguang.worker

import android.content.Context
import androidx.hilt.work.HiltWorker
import androidx.work.CoroutineWorker
import androidx.work.WorkerParameters
import dagger.assisted.Assisted
import dagger.assisted.AssistedInject
import tw.lostfound.shiguang.core.prefs.AppPrefs
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.service.PushNotifyService

@HiltWorker
class NotificationPollWorker @AssistedInject constructor(
    @Assisted appContext: Context,
    @Assisted params: WorkerParameters,
    private val api: ApiService,
    private val prefs: AppPrefs,
) : CoroutineWorker(appContext, params) {

    override suspend fun doWork(): Result {
        if (!prefs.getServerConfigOnce().isPaired || !prefs.getSessionOnce().isLoggedIn) {
            return Result.success()
        }
        return try {
            val resp = api.listNotifications()
            val unread = resp.notifications.filter { !it.read }
            unread.take(3).forEach { PushNotifyService.showAlertNotification(applicationContext, it) }
            Result.success()
        } catch (_: Exception) {
            Result.retry()
        }
    }
}
