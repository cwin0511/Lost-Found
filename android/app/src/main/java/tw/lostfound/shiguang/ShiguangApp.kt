package tw.lostfound.shiguang

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.os.Build
import androidx.hilt.work.HiltWorkerFactory
import androidx.work.Configuration
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import coil.ImageLoader
import coil.ImageLoaderFactory
import dagger.hilt.android.HiltAndroidApp
import tw.lostfound.shiguang.service.PushNotifyService
import tw.lostfound.shiguang.worker.NotificationPollWorker
import java.util.concurrent.TimeUnit
import javax.inject.Inject

@HiltAndroidApp
class ShiguangApp : Application(), Configuration.Provider, ImageLoaderFactory {

    @Inject lateinit var workerFactory: HiltWorkerFactory
    @Inject lateinit var coilLoader: ImageLoader

    override val workManagerConfiguration: Configuration
        get() = Configuration.Builder()
            .setWorkerFactory(workerFactory)
            .build()

    override fun newImageLoader(): ImageLoader = coilLoader

    override fun onCreate() {
        super.onCreate()
        createChannels()
        val pollReq = PeriodicWorkRequestBuilder<NotificationPollWorker>(15, TimeUnit.MINUTES).build()
        WorkManager.getInstance(this).enqueueUniquePeriodicWork(
            "shiguang_notif_poll",
            ExistingPeriodicWorkPolicy.KEEP,
            pollReq,
        )
    }

    private fun createChannels() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(
                NotificationChannel(
                    PushNotifyService.CHANNEL_SERVICE,
                    "背景連線與上傳",
                    NotificationManager.IMPORTANCE_LOW,
                )
            )
            nm.createNotificationChannel(
                NotificationChannel(
                    PushNotifyService.CHANNEL_ALERTS,
                    "失物比對與認領通知",
                    NotificationManager.IMPORTANCE_HIGH,
                )
            )
        }
    }
}
