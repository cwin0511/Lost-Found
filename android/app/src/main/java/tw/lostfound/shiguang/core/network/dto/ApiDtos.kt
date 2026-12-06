package tw.lostfound.shiguang.core.network.dto

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonElement

@Serializable
data class LoginRequest(val username: String, val password: String)

@Serializable
data class RefreshRequest(val refresh_token: String)

@Serializable
data class TokenResponse(
    val access_token: String,
    val refresh_token: String,
    val token_type: String = "bearer",
    val role: String = "owner",
    val display_name: String = "",
)

@Serializable
data class UserMeResponse(
    val id: Int,
    val username: String,
    val role: String,
    val display_name: String,
)

@Serializable
data class LocationNode(
    val id: Int,
    val parent_id: Int? = null,
    val name: String,
    val level: Int,
    val children: List<LocationNode> = emptyList(),
)

@Serializable
data class LocationsResponse(val locations: List<LocationNode>)

@Serializable
data class CategoriesResponse(
    val categories: List<String>,
    val subcategories: Map<String, List<String>>,
    val materials: List<String>,
    val colors: List<String>,
)

@Serializable
data class CreateItemResponse(val id: String)

@Serializable
data class DeleteItemResponse(val deleted: Boolean = true, val item_id: String = "")

@Serializable
data class UploadFrameResponse(
    val status: String,
    val filename: String,
    val sha256: String,
)

@Serializable
data class SubmitItemRequest(
    val found_at: String,
    val location_id: Int,
    val storage_slot: String? = null,
    val notes: String? = null,
)

@Serializable
data class SubmitItemResponse(
    val item_id: String,
    val job_id: Int,
    val status: String,
)

@Serializable
data class JobStatusDto(
    val id: Int,
    val status: String,
    val step: String,
    val progress: Int,
    val error: String? = null,
)

@Serializable
data class RetakeGuideDto(
    val sector: String = "",
    val elevation: String = "",
    val azimuth_deg: Double? = null,
    val elevation_deg: Double? = null,
    val score: Double = 0.0,
    val reason: String = "",
    val hint: String = "",
)

@Serializable
data class ItemStatusResponse(
    val item_id: String,
    val item_status: String,
    val quality_score: Double? = null,
    val render_mode: String? = null,
    val job: JobStatusDto? = null,
    val retake_count: Int = 0,
    val retake_guides: List<RetakeGuideDto> = emptyList(),
    val preview_ready: Boolean = false,
)

@Serializable
data class StartRetakeResponse(
    val item_id: String,
    val session: String,
    val retake_count: Int,
    val retake_guides: List<RetakeGuideDto> = emptyList(),
    val found_at: String? = null,
    val location_id: Int? = null,
    val storage_slot: String? = null,
    val notes: String? = null,
)

@Serializable
data class DimsCm(
    val length: Double? = null,
    val width: Double? = null,
    val height: Double? = null,
)

@Serializable
data class ItemDto(
    val id: String,
    val status: String,
    val found_at: String? = null,
    val location_id: Int? = null,
    val location_name: String = "",
    val created_at: String = "",
    val updated_at: String = "",
    val category: String? = null,
    val subcategory: String? = null,
    val colors: List<String> = emptyList(),
    val material: String? = null,
    val has_logo: Boolean? = null,
    val has_charm: Boolean? = null,
    val tags: List<String> = emptyList(),
    val dims_cm: DimsCm? = null,
    val is_sensitive: Boolean = false,
    val quality_score: Double? = null,
    val render_mode: String? = null,
    val retake_count: Int = 0,
    val photos: List<String> = emptyList(),
    val caption: String? = null,
    val brand_text: String? = null,
    val storage_slot: String? = null,
    val notes: String? = null,
    val similarity: Double? = null,
)

@Serializable
data class ItemListResponse(
    val items: List<ItemDto>,
    val total: Int,
)

@Serializable
data class SearchRequestDto(
    val query: String? = null,
    val category: String? = null,
    val color: String? = null,
    val location_id: Int? = null,
    val found_from: String? = null,
    val found_to: String? = null,
)

@Serializable
data class NarrowQuestionDto(
    val attribute: String,
    val question: String,
    val options: List<String>,
    val remaining_count: Int,
)

@Serializable
data class AnsweredStepDto(
    val attribute: String,
    val question: String = "",
    val answer: String,
)

@Serializable
data class SearchResponseDto(
    val session_id: String,
    val items: List<ItemDto>,
    val other_possible: List<ItemDto> = emptyList(),
    val next_question: NarrowQuestionDto? = null,
    val query_features: List<String> = emptyList(),
    val extracted_keywords: List<String> = emptyList(),
    val total_candidates: Int = 0,
    val can_back: Boolean = false,
    val answered_steps: List<AnsweredStepDto> = emptyList(),
    val ai_assist_pending: Boolean = false,
)

@Serializable
data class AiAssistResponseDto(
    val session_id: String,
    val provider_badge: String = "",
    val intent_hint: String = "",
    val suggested_categories: List<String> = emptyList(),
    val suggested_keywords: List<String> = emptyList(),
    val ai_question: NarrowQuestionDto? = null,
)

@Serializable
data class AnswerRequestDto(
    val attribute: String,
    val answer: String,
)

@Serializable
data class ClaimCreateDto(
    val item_id: String,
    val answers: Map<String, String>,
)

@Serializable
data class ClaimDto(
    val id: Int,
    val item_id: String,
    val user_id: Int,
    val claimant_name: String? = null,
    val answers: Map<String, String> = emptyMap(),
    val status: String,
    val admin_note: String? = null,
    val created_at: String,
    val item_category: String? = null,
    val item_subcategory: String? = null,
    val item_status: String? = null,
)

@Serializable
data class ClaimReviewRequestDto(
    val decision: String,
    val admin_note: String? = null,
)

@Serializable
data class ClaimListResponse(val claims: List<ClaimDto>)

@Serializable
data class LostReportCreateJson(
    val description: String,
    val category: String? = null,
    val colors: List<String> = emptyList(),
    val time_from: String? = null,
    val time_to: String? = null,
    val location_id: Int? = null,
)

@Serializable
data class LostReportDto(
    val id: Int,
    val user_id: Int,
    val description: String,
    val category: String? = null,
    val colors: List<String> = emptyList(),
    val matched_item_ids: List<String> = emptyList(),
    val time_from: String? = null,
    val time_to: String? = null,
    val location_id: Int? = null,
    val status: String,
    val created_at: String,
)

@Serializable
data class LostReportListResponse(val lost_reports: List<LostReportDto>)

@Serializable
data class NotificationDto(
    val id: Int = 0,
    val type: String = "",
    val title: String = "",
    val body: String = "",
    val payload: Map<String, JsonElement> = emptyMap(),
    val read: Boolean = false,
    val created_at: String = "",
)

@Serializable
data class NotificationListResponse(
    val unread_count: Int = 0,
    val notifications: List<NotificationDto> = emptyList(),
)

@Serializable
data class AppLatestDto(
    val version_code: Int = 1,
    val version_name: String = "1.0.0",
    val download_path: String = "/download",
    val has_apk: Boolean = false,
    val notes: String = "",
)
