package tw.lostfound.shiguang

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.ExperimentalSharedTransitionApi
import androidx.compose.animation.SharedTransitionLayout
import androidx.compose.runtime.*
import androidx.core.content.ContextCompat
import androidx.core.splashscreen.SplashScreen.Companion.installSplashScreen
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import dagger.hilt.android.AndroidEntryPoint
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import tw.lostfound.shiguang.core.prefs.AppPrefs
import tw.lostfound.shiguang.service.PushNotifyService
import tw.lostfound.shiguang.ui.claim.ClaimReviewScreen
import tw.lostfound.shiguang.ui.claim.ClaimScreen
import tw.lostfound.shiguang.ui.claim.LostReportScreen
import tw.lostfound.shiguang.ui.claim.NotificationsScreen
import tw.lostfound.shiguang.ui.claim.SettingsScreen
import tw.lostfound.shiguang.ui.detail.ItemDetailScreen
import tw.lostfound.shiguang.ui.home.AnimatedSplashScreen
import tw.lostfound.shiguang.ui.home.HomeScreen
import tw.lostfound.shiguang.ui.pair.LoginScreen
import tw.lostfound.shiguang.ui.pair.PairScreen
import tw.lostfound.shiguang.ui.scan.PhotoCaptureScreen
import tw.lostfound.shiguang.ui.scan.InfoFormScreen
import tw.lostfound.shiguang.ui.scan.MultiPhotoPreviewScreen
import tw.lostfound.shiguang.ui.scan.ProcessingAndRetakeScreen
import tw.lostfound.shiguang.ui.search.SearchScreen
import tw.lostfound.shiguang.ui.theme.ShiguangTheme
import javax.inject.Inject

@AndroidEntryPoint
class MainActivity : ComponentActivity() {

    @Inject lateinit var prefs: AppPrefs

    private val notifPermLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { }

    @OptIn(ExperimentalSharedTransitionApi::class)
    override fun onCreate(savedInstanceState: Bundle?) {
        installSplashScreen()
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()

        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }

        val initialCfg = runBlocking { prefs.getServerConfigOnce() }
        val initialSession = runBlocking { prefs.sessionState.first() }
        if (initialCfg.isPaired && initialSession.isLoggedIn) {
            PushNotifyService.start(this)
        }

        setContent {
            ShiguangTheme {
                val nav = rememberNavController()
                SharedTransitionLayout {
                    NavHost(navController = nav, startDestination = "splash") {
                        composable("splash") {
                            AnimatedSplashScreen(
                                sharedScope = this@SharedTransitionLayout,
                                animatedScope = this@composable,
                                onDone = {
                                    val dest = when {
                                        !initialCfg.isPaired -> "pair"
                                        !initialSession.isLoggedIn -> "login"
                                        else -> "home"
                                    }
                                    nav.navigate(dest) {
                                        popUpTo("splash") { inclusive = true }
                                    }
                                },
                            )
                        }
                        composable("pair") {
                            PairScreen(
                                onPaired = {
                                    nav.navigate("login") {
                                        popUpTo("pair") { inclusive = true }
                                    }
                                }
                            )
                        }
                        composable("login") {
                            LoginScreen(
                                onLoggedIn = {
                                    nav.navigate("home") {
                                        popUpTo("login") { inclusive = true }
                                    }
                                },
                                onRepair = { nav.navigate("pair") },
                            )
                        }
                        composable("home") {
                            HomeScreen(
                                sharedScope = this@SharedTransitionLayout,
                                animatedScope = this@composable,
                                onStartScan = { nav.navigate("capture?retake=false") },
                                onOpenSearch = { nav.navigate("search") },
                                onOpenLostReport = { nav.navigate("lost_report") },
                                onOpenNotifications = { nav.navigate("notifications") },
                                onOpenSettings = { nav.navigate("settings") },
                                onOpenItemDetail = { id -> nav.navigate("detail/$id") },
                                onOpenRetakeItem = { id -> nav.navigate("processing/$id") },
                                onOpenClaimReview = { nav.navigate("claim_review") },
                            )
                        }
                        composable(
                            route = "capture?retake={retake}",
                            arguments = listOf(navArgument("retake") { type = NavType.BoolType; defaultValue = false }),
                        ) { backStack ->
                            val isRetake = backStack.arguments?.getBoolean("retake") ?: false
                            PhotoCaptureScreen(
                                retakeMode = isRetake,
                                onBack = { nav.popBackStack() },
                                onFinishedCapture = { nav.navigate("photo_preview") },
                            )
                        }
                            composable("photo_preview") {
                                MultiPhotoPreviewScreen(
                                onBackToRetake = { nav.popBackStack() },
                                onContinueToForm = { nav.navigate("info_form") },
                                onQuickSubmitRetake = { key ->
                                    nav.navigate("processing/$key") {
                                        popUpTo("home")
                                    }
                                },
                            )
                        }
                        composable("info_form") {
                            InfoFormScreen(
                                onSubmitted = { key ->
                                    nav.navigate("processing/$key") {
                                        popUpTo("home")
                                    }
                                }
                            )
                        }
                        composable(
                            route = "processing/{itemKey}",
                            arguments = listOf(navArgument("itemKey") { type = NavType.StringType }),
                        ) { backStack ->
                            val key = backStack.arguments?.getString("itemKey").orEmpty()
                            ProcessingAndRetakeScreen(
                                itemOrWorkKey = key,
                                onDoneAvailable = { id -> nav.navigate("detail/$id") },
                                onStartRetakeCapture = { nav.navigate("capture?retake=true") },
                                onBackHome = { nav.popBackStack("home", inclusive = false) },
                            )
                        }
                        composable("search") {
                            SearchScreen(
                                onBack = { nav.popBackStack() },
                                onOpenItem = { id -> nav.navigate("detail/$id") },
                                onOpenLostReport = { nav.navigate("lost_report") },
                            )
                        }
                        composable(
                            route = "detail/{itemId}",
                            arguments = listOf(navArgument("itemId") { type = NavType.StringType }),
                        ) { backStack ->
                            val iid = backStack.arguments?.getString("itemId").orEmpty()
                            ItemDetailScreen(
                                itemId = iid,
                                onBack = { nav.popBackStack() },
                                onStartClaim = { id -> nav.navigate("claim/$id") },
                            )
                        }
                        composable(
                            route = "claim/{itemId}",
                            arguments = listOf(navArgument("itemId") { type = NavType.StringType }),
                        ) { backStack ->
                            val iid = backStack.arguments?.getString("itemId").orEmpty()
                            ClaimScreen(itemId = iid, onBack = { nav.popBackStack() })
                        }
                        composable("claim_review") {
                            ClaimReviewScreen(
                                onBack = { nav.popBackStack() },
                                onOpenItem = { id -> nav.navigate("detail/$id") },
                            )
                        }
                        composable("lost_report") {
                            LostReportScreen(
                                onBack = { nav.popBackStack() },
                                onOpenItem = { id -> nav.navigate("detail/$id") },
                            )
                        }
                        composable("notifications") {
                            NotificationsScreen(
                                onBack = { nav.popBackStack() },
                                onOpenItem = { id -> nav.navigate("detail/$id") },
                            )
                        }
                        composable("settings") {
                            SettingsScreen(
                                onBack = { nav.popBackStack() },
                                onRepair = { nav.navigate("pair") },
                                onLoggedOut = {
                                    nav.navigate("login") {
                                        popUpTo("home") { inclusive = true }
                                    }
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}
