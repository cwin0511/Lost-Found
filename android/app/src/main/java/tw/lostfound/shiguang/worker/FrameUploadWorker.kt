package tw.lostfound.shiguang.worker

import android.app.Notification
import android.content.Context
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.exifinterface.media.ExifInterface
import androidx.hilt.work.HiltWorker
import androidx.work.CoroutineWorker
import androidx.work.ForegroundInfo
import androidx.work.WorkerParameters
import dagger.assisted.Assisted
import dagger.assisted.AssistedInject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import tw.lostfound.shiguang.R
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.dto.SubmitItemRequest
import tw.lostfound.shiguang.ui.scan.LocalCapturedFrame
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.atomic.AtomicInteger

@HiltWorker
class FrameUploadWorker @AssistedInject constructor(
    @Assisted appContext: Context,
    @Assisted params: WorkerParameters,
    private val api: ApiService,
    private val json: Json,
) : CoroutineWorker(appContext, params) {

    override suspend fun getForegroundInfo(): ForegroundInfo = buildForegroundInfo("準備上傳掃描照片...")

    private fun buildForegroundInfo(text: String): ForegroundInfo {
        val notif: Notification = NotificationCompat.Builder(applicationContext, CHANNEL_SERVICE)
            .setContentTitle("拾光物品照片上傳")
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_shiguang_logo)
            .setOngoing(true)
            .build()
        return if (Build.VERSION.SDK_INT >= 29) {
            ForegroundInfo(NOTIF_UPLOAD_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } else {
            ForegroundInfo(NOTIF_UPLOAD_ID, notif)
        }
    }

    override suspend fun doWork(): Result {
        val manifestPath = inputData.getString(KEY_MANIFEST_PATH)
            ?: return failureResult("找不到掃描照片清單。")
        val manifestFile = File(manifestPath)
        if (!manifestFile.isFile) return failureResult("掃描照片清單已遺失，請重新掃描。")

        val frames = try {
            json.decodeFromString<List<LocalCapturedFrame>>(manifestFile.readText())
        } catch (_: Exception) {
            return failureResult("無法讀取掃描照片清單，請重新掃描。")
        }
        val serverIdFile = File(manifestFile.parentFile, "server_item_id.txt")
        val savedId = if (serverIdFile.isFile) {
            try {
                serverIdFile.readText().trim().takeIf { it.isNotBlank() }
            } catch (_: Exception) {
                return failureResult("無法讀取伺服器物品編號，請重新送出。")
            }
        } else {
            null
        }
        val existingId = inputData.getString(KEY_EXISTING_ITEM_ID)?.takeIf { it.isNotBlank() }
            ?: savedId
        val missingFrame = frames.firstOrNull { !File(it.filePath).isFile }
        if (missingFrame != null) {
            return failureResult("掃描照片已遺失：${File(missingFrame.filePath).name}")
        }

        val foundAt = inputData.getString(KEY_FOUND_AT)
            ?: return failureResult("缺少拾獲時間，無法送出。")
        val locationId = inputData.getInt(KEY_LOCATION_ID, -1)
        if (locationId <= 0) return failureResult("缺少有效的拾獲地點，無法送出。")
        val storageSlot = inputData.getString(KEY_STORAGE_SLOT)
        val notes = inputData.getString(KEY_NOTES)

        var itemId: String? = existingId
        return try {
            setForeground(buildForegroundInfo("建立失物建檔工作..."))
            val resolvedItemId = existingId ?: api.createItem().id.also { serverIdFile.writeText(it) }
            itemId = resolvedItemId
            if (existingId != null) {
                val currentStatus = api.getItemStatus(resolvedItemId).item_status
                if (currentStatus in setOf("processing", "available", "claim_pending")) {
                    return Result.success(
                        androidx.work.workDataOf(KEY_RESULT_ITEM_ID to resolvedItemId)
                    )
                }
            }

            setForeground(buildForegroundInfo("平行加速上傳 ${frames.size} 張照片..."))
            val uploaded = AtomicInteger(0)
            coroutineScope {
                frames.map { frame ->
                    async(Dispatchers.IO) {
                        val f = File(frame.filePath)
                        if (!f.isFile) return@async
                        val payloadBytes = compressFrameForUpload(f)
                        val filePart = MultipartBody.Part.createFormData(
                            "file",
                            f.name,
                            payloadBytes.toRequestBody("image/jpeg".toMediaType()),
                        )
                        val poseMap = buildMap<String, Any?> {
                            put("az", frame.azimuthDeg)
                            put("el", frame.elevationDeg)
                            if (frame.arPosition != null && frame.arPosition.size == 3) {
                                put("position", frame.arPosition)
                            }
                        }
                        val poseJson = json.encodeToString(
                            kotlinx.serialization.json.JsonObject(
                                poseMap.mapValues { (_, v) ->
                                    when (v) {
                                        is Float -> kotlinx.serialization.json.JsonPrimitive(v)
                                        is List<*> -> kotlinx.serialization.json.JsonArray(
                                            v.filterIsInstance<Float>().map { kotlinx.serialization.json.JsonPrimitive(it) }
                                        )
                                        else -> kotlinx.serialization.json.JsonNull
                                    }
                                }
                            )
                        ).toRequestBody("application/json".toMediaType())

                        api.uploadFrame(
                            itemId = resolvedItemId,
                            idx = frame.idx,
                            session = frame.session,
                            file = filePart,
                            pose = poseJson,
                        )
                        val done = uploaded.incrementAndGet()
                        setForeground(buildForegroundInfo("上傳中 ($done/${frames.size})"))
                    }
                }.awaitAll()
            }

            setForeground(buildForegroundInfo("送出照片去背與特徵辨識..."))
            api.submitItem(
                itemId = resolvedItemId,
                body = SubmitItemRequest(
                    found_at = foundAt,
                    location_id = locationId,
                    storage_slot = storageSlot?.takeIf { it.isNotBlank() },
                    notes = notes?.takeIf { it.isNotBlank() },
                ),
            )
            Result.success(androidx.work.workDataOf(KEY_RESULT_ITEM_ID to resolvedItemId))
        } catch (exception: Exception) {
            if (runAttemptCount < 5) {
                Result.retry()
            } else {
                val detail = exception.localizedMessage
                    ?.takeIf { it.isNotBlank() }
                    ?.take(160)
                    ?: exception.javaClass.simpleName
                Result.failure(
                    androidx.work.workDataOf(
                        KEY_ERROR to "照片上傳失敗：$detail",
                        KEY_RESULT_ITEM_ID to itemId.orEmpty(),
                    )
                )
            }
        }
    }

    private fun compressFrameForUpload(file: File, maxDim: Int = 1600, quality: Int = 84): ByteArray {
        if (file.length() <= 350L * 1024L) return file.readBytes()
        return runCatching {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeFile(file.absolutePath, bounds)
            val srcW = bounds.outWidth
            val srcH = bounds.outHeight
            if (srcW <= 0 || srcH <= 0) return file.readBytes()
            var sample = 1
            while (maxOf(srcW / sample, srcH / sample) > maxDim * 2) sample *= 2
            val decoded = BitmapFactory.decodeFile(
                file.absolutePath,
                BitmapFactory.Options().apply { inSampleSize = sample }
            ) ?: return file.readBytes()
            val orient = runCatching {
                ExifInterface(file.absolutePath).getAttributeInt(
                    ExifInterface.TAG_ORIENTATION,
                    ExifInterface.ORIENTATION_NORMAL,
                )
            }.getOrDefault(ExifInterface.ORIENTATION_NORMAL)
            val rotDeg = when (orient) {
                ExifInterface.ORIENTATION_ROTATE_90 -> 90f
                ExifInterface.ORIENTATION_ROTATE_180 -> 180f
                ExifInterface.ORIENTATION_ROTATE_270 -> 270f
                else -> 0f
            }
            val longest = maxOf(decoded.width, decoded.height)
            val scale = if (longest > maxDim) maxDim.toFloat() / longest else 1f
            val finalBmp = if (rotDeg != 0f || scale < 1f) {
                val m = Matrix().apply {
                    if (scale < 1f) postScale(scale, scale)
                    if (rotDeg != 0f) postRotate(rotDeg)
                }
                Bitmap.createBitmap(decoded, 0, 0, decoded.width, decoded.height, m, true).also {
                    if (it !== decoded) decoded.recycle()
                }
            } else {
                decoded
            }
            val bos = ByteArrayOutputStream()
            finalBmp.compress(Bitmap.CompressFormat.JPEG, quality, bos)
            finalBmp.recycle()
            bos.toByteArray()
        }.getOrElse { file.readBytes() }
    }

    private fun failureResult(message: String): Result =
        Result.failure(androidx.work.workDataOf(KEY_ERROR to message))

    companion object {
        const val CHANNEL_SERVICE = "shiguang_service"
        const val NOTIF_UPLOAD_ID = 2002
        const val KEY_MANIFEST_PATH = "manifest_path"
        const val KEY_EXISTING_ITEM_ID = "existing_item_id"
        const val KEY_FOUND_AT = "found_at"
        const val KEY_LOCATION_ID = "location_id"
        const val KEY_STORAGE_SLOT = "storage_slot"
        const val KEY_NOTES = "notes"
        const val KEY_RESULT_ITEM_ID = "result_item_id"
        const val KEY_ERROR = "error"
    }
}
