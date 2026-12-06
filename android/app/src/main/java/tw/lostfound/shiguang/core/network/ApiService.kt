package tw.lostfound.shiguang.core.network

import okhttp3.MultipartBody
import okhttp3.RequestBody
import okhttp3.ResponseBody
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.Multipart
import retrofit2.http.POST
import retrofit2.http.PUT
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.Query
import retrofit2.http.Streaming
import tw.lostfound.shiguang.core.network.dto.*

interface ApiService {
    @POST("api/auth/login")
    suspend fun login(@Body body: LoginRequest): TokenResponse

    @POST("api/auth/refresh")
    suspend fun refresh(@Body body: RefreshRequest): TokenResponse

    @POST("api/auth/logout")
    suspend fun logout(@Body body: RefreshRequest): Map<String, Boolean>

    @GET("api/me")
    suspend fun me(): UserMeResponse

    @GET("api/locations")
    suspend fun getLocations(): LocationsResponse

    @GET("api/categories")
    suspend fun getCategories(): CategoriesResponse

    @GET("api/app/latest")
    suspend fun getLatestApp(): AppLatestDto

    @POST("api/items")
    suspend fun createItem(): CreateItemResponse

    @Multipart
    @PUT("api/items/{id}/frames/{idx}")
    suspend fun uploadFrame(
        @Path("id") itemId: String,
        @Path("idx") idx: Int,
        @Query("session") session: String,
        @Part file: MultipartBody.Part,
        @Part("pose") pose: RequestBody? = null,
    ): UploadFrameResponse

    @POST("api/items/{id}/submit")
    suspend fun submitItem(
        @Path("id") itemId: String,
        @Body body: SubmitItemRequest,
    ): SubmitItemResponse

    @GET("api/items")
    suspend fun listItems(
        @Query("status") status: String? = null,
        @Query("limit") limit: Int = 20,
    ): ItemListResponse

    @GET("api/items/{id}")
    suspend fun getItem(@Path("id") itemId: String): ItemDto

    @GET("api/items/{id}/status")
    suspend fun getItemStatus(@Path("id") itemId: String): ItemStatusResponse

    @Streaming
    @GET("api/items/{id}/preview")
    suspend fun getQuickPhotoPreview(@Path("id") itemId: String): ResponseBody

    @POST("api/items/{id}/retake")
    suspend fun startRetake(@Path("id") itemId: String): StartRetakeResponse

    @POST("api/items/{id}/publish-photo")
    suspend fun publishPhotoMode(@Path("id") itemId: String): SubmitItemResponse

    @DELETE("api/items/{id}")
    suspend fun deleteItem(@Path("id") itemId: String): DeleteItemResponse

    @POST("api/search")
    suspend fun search(@Body body: SearchRequestDto): SearchResponseDto

    @Multipart
    @POST("api/search/image")
    suspend fun searchImage(
        @Part file: MultipartBody.Part,
        @Part("query") query: RequestBody? = null,
        @Part("category") category: RequestBody? = null,
        @Part("location_id") locationId: RequestBody? = null,
    ): SearchResponseDto

    @POST("api/search/{sid}/answer")
    suspend fun answerNarrowing(
        @Path("sid") sessionId: String,
        @Body body: AnswerRequestDto,
    ): SearchResponseDto

    @POST("api/search/{sid}/back")
    suspend fun backNarrowing(@Path("sid") sessionId: String): SearchResponseDto

    @POST("api/search/{sid}/ai-assist")
    suspend fun aiAssistSearch(@Path("sid") sessionId: String): AiAssistResponseDto

    @POST("api/claims")
    suspend fun submitClaim(@Body body: ClaimCreateDto): ClaimDto

    @GET("api/claims")
    suspend fun listClaims(): ClaimListResponse

    @POST("api/claims/{id}/review")
    suspend fun reviewClaim(
        @Path("id") claimId: Int,
        @Body body: ClaimReviewRequestDto,
    ): ClaimDto

    @POST("api/lost-reports")
    suspend fun createLostReport(@Body body: LostReportCreateJson): LostReportDto

    @Multipart
    @POST("api/lost-reports")
    suspend fun createLostReportMultipart(
        @Part("description") description: RequestBody,
        @Part("category") category: RequestBody? = null,
        @Part("colors") colors: RequestBody? = null,
        @Part("time_from") timeFrom: RequestBody? = null,
        @Part("time_to") timeTo: RequestBody? = null,
        @Part("location_id") locationId: RequestBody? = null,
        @Part file: MultipartBody.Part? = null,
    ): LostReportDto

    @GET("api/lost-reports")
    suspend fun listLostReports(): LostReportListResponse

    @GET("api/notifications")
    suspend fun listNotifications(): NotificationListResponse

    @POST("api/notifications/{id}/read")
    suspend fun markNotificationRead(@Path("id") id: Int): Map<String, Boolean>
}
