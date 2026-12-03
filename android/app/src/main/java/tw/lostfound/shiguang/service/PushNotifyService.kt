package tw.lostfound.shiguang.service

import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.serialization.json.Json
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import tw.lostfound.shiguang.MainActivity
import tw.lostfound.shiguang.R
import tw.lostfound.shiguang.core.network.EndpointSelector
import tw.lostfound.shiguang.core.network.dto.NotificationDto
import tw.lostfound.shiguang.core.prefs.AppPrefs
import javax.inject.Inject

@AndroidEntryPoint
class PushNotifyService : Service() {

    @Inject lateinit var okHttp: OkHttpClient
    @Inject lateinit var prefs: AppPrefs
    @Inject lateinit var selector: EndpointSelector
    @Inject lateinit var json: Json

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var wsLoopJob: Job? = null
    private var activeWs: WebSocket? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val notif = NotificationCompat.Builder(this, CHANNEL_SERVICE)
            .setContentTitle("拾光即時通知連線中")
            .setContentText("背景接收失物比對與認領狀態更新")
            .setSmallIcon(R.drawable.ic_shiguang_logo)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setOngoing(true)
            .build()

        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIF_FG_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_REMOTE_MESSAGING)
        } else {
            startForeground(NOTIF_FG_ID, notif)
        }

        if (wsLoopJob?.isActive != true) {
            wsLoopJob = scope.launch { runReconnectLoop() }
        }
        return START_STICKY
    }

    private suspend fun runReconnectLoop() {
        var backoffMs = 3_000L
        while (scope.isActive) {
            val enabled = prefs.getServerConfigOnce().isPaired
            val session = prefs.getSessionOnce()
            val baseUrl = selector.activeBaseUrl()
            if (!enabled || !session.isLoggedIn || baseUrl.isBlank()) {
                delay(15_000L)
                continue
            }

            val wsUrl = baseUrl.replaceFirst("https://", "wss://") + "/ws/notify?token=${session.accessToken}"
            val req = Request.Builder().url(wsUrl).build()
            var connected = false
            val closedSignal = kotlinx.coroutines.CompletableDeferred<Unit>()

            activeWs = okHttp.newWebSocket(
                req,
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        connected = true
                        backoffMs = 3_000L
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        runCatching {
                            val dto = json.decodeFromString<NotificationDto>(text)
                            if (dto.type != "connected" && dto.type != "pong" && dto.title.isNotBlank()) {
                                showAlertNotification(applicationContext, dto)
                            }
                        }
                    }

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                        closedSignal.complete(Unit)
                    }

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        closedSignal.complete(Unit)
                    }
                },
            )

            val pingJob = scope.launch {
                while (scope.isActive && !closedSignal.isCompleted) {
                    delay(25_000L)
                    activeWs?.send("ping")
                }
            }
            closedSignal.await()
            pingJob.cancel()
            activeWs?.cancel()
            activeWs = null

            delay(if (connected) 3_000L else backoffMs)
            backoffMs = (backoffMs * 2).coerceAtMost(60_000L)
        }
    }

    override fun onDestroy() {
        activeWs?.cancel()
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        const val CHANNEL_SERVICE = "shiguang_service"
        const val CHANNEL_ALERTS = "shiguang_alerts"
        const val NOTIF_FG_ID = 1001

        fun start(context: Context) {
            val intent = Intent(context, PushNotifyService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, PushNotifyService::class.java))
        }

        fun showAlertNotification(context: Context, dto: NotificationDto) {
            val tapIntent = Intent(context, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
                putExtra("open_route", "notifications")
            }
            val pi = PendingIntent.getActivity(
                context,
                dto.id,
                tapIntent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
            )
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val n = NotificationCompat.Builder(context, CHANNEL_ALERTS)
                .setSmallIcon(R.drawable.ic_shiguang_logo)
                .setContentTitle(dto.title)
                .setContentText(dto.body)
                .setStyle(NotificationCompat.BigTextStyle().bigText(dto.body))
                .setAutoCancel(true)
                .setContentIntent(pi)
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .build()
            nm.notify(3000 + dto.id, n)
        }
    }
}
