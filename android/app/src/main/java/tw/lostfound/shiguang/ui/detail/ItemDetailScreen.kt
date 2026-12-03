package tw.lostfound.shiguang.ui.detail

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.VerifiedUser
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import coil.compose.AsyncImage
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.dto.ItemDto
import javax.inject.Inject

@HiltViewModel
class ItemDetailViewModel @Inject constructor(
    private val api: ApiService,
) : ViewModel() {

    private val _item = MutableStateFlow<ItemDto?>(null)
    val item = _item.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    fun load(itemId: String) {
        viewModelScope.launch {
            _error.value = null
            runCatching { api.getItem(itemId) }
                .onSuccess { _item.value = it }
                .onFailure { _error.value = "載入失敗：${it.message}" }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun ItemDetailScreen(
    itemId: String,
    onBack: () -> Unit,
    onStartClaim: (String) -> Unit,
    vm: ItemDetailViewModel = hiltViewModel(),
) {
    val item by vm.item.collectAsState()
    val error by vm.error.collectAsState()

    LaunchedEffect(itemId) { vm.load(itemId) }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Text(
                        item?.subcategory ?: item?.category ?: "物品照片"
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回") }
                },
            )
        },
        bottomBar = {
            val canClaim = item?.status == "available"
            Surface(shadowElevation = 8.dp) {
                Box(modifier = Modifier.fillMaxWidth().padding(16.dp)) {
                    Button(
                        onClick = { onStartClaim(itemId) },
                        enabled = canClaim,
                        modifier = Modifier.fillMaxWidth().height(50.dp),
                    ) {
                        Icon(Icons.Default.VerifiedUser, contentDescription = null)
                        Spacer(Modifier.width(8.dp))
                        Text(if (canClaim) "申請認領此物品" else "目前狀態（${item?.status ?: ""}）不可認領")
                    }
                }
            }
        },
    ) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()),
        ) {
            val fallbackPhoto = if (item?.render_mode == "photo") "photo.png" else "thumb.jpg"
            val photoFiles = item?.photos.orEmpty().ifEmpty { listOf(fallbackPhoto) }
            LazyRow(
                modifier = Modifier.fillMaxWidth().height(350.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                contentPadding = PaddingValues(horizontal = 12.dp),
            ) {
                items(photoFiles) { fileName ->
                    AsyncImage(
                        model = "${PLACEHOLDER_BASE_URL}api/items/$itemId/files/$fileName",
                        contentDescription = "物品多角度照片",
                        contentScale = ContentScale.Fit,
                        modifier = Modifier
                            .fillParentMaxWidth()
                            .background(Color(0xFFF1F5F9)),
                    )
                }
            }

            if (error != null) {
                Text(error.orEmpty(), color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(12.dp))
            }

            item?.let { itDto ->
                Column(modifier = Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        AssistChip(onClick = {}, label = { Text(itDto.category ?: "未分類") })
                        itDto.subcategory?.let { sub -> AssistChip(onClick = {}, label = { Text(sub) }) }
                        if (itDto.is_sensitive) {
                            AssistChip(onClick = {}, label = { Text("已模糊敏感個資") })
                        }
                    }

                    Text(
                        itDto.caption ?: if (itDto.is_sensitive) "此物品包含個人證件資訊，細節已自動隱藏，請直接申請認領核對。" else "尚無描述",
                        style = MaterialTheme.typography.bodyLarge,
                    )

                    ElevatedCard(modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(14.dp)) {
                        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            DetailRow("顏色", itDto.colors.joinToString("、").ifBlank { "未知" })
                            DetailRow("材質", itDto.material ?: "未知")
                            DetailRow("拾獲時間", itDto.found_at?.take(16)?.replace("T", " ") ?: "未知")
                            if (itDto.brand_text != null) DetailRow("品牌標誌", itDto.brand_text)
                            itDto.dims_cm?.let { d ->
                                DetailRow("預估尺寸", "${d.length ?: "?"} × ${d.width ?: "?"} × ${d.height ?: "?"} cm")
                            }
                            if (itDto.storage_slot != null) DetailRow("保管位置", itDto.storage_slot)
                        }
                    }

                    if (itDto.tags.isNotEmpty()) {
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            itDto.tags.forEach { tg -> SuggestionChip(onClick = {}, label = { Text("#$tg") }) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun DetailRow(label: String, value: String) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        Text(label, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
        Text(value, fontWeight = FontWeight.Medium, style = MaterialTheme.typography.bodyMedium)
    }
}
