package app.mirrormere.android.ui.screens

import android.os.Build
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Key
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.ApiClientFactory
import app.mirrormere.android.data.model.CreateTokenRequest
import app.mirrormere.android.data.model.LoginRequest
import app.mirrormere.android.data.model.MfaVerifyRequest
import app.mirrormere.android.data.prefs.AppPrefs
import app.mirrormere.android.ui.theme.MirrormereColors
import kotlinx.coroutines.launch

@Composable
fun ConnectScreen(
    prefs: AppPrefs,
    onConnected: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var mode by remember { mutableStateOf("password") } // "password" | "token"
    var serverUrl by remember { mutableStateOf(prefs.serverUrl) }
    var username by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var mfaCode by remember { mutableStateOf("") }
    var mfaRequired by remember { mutableStateOf(false) }
    var manualToken by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(prefs.secureStorageError) }

    // Keep cookie jar & CSRF across the login -> MFA -> mint device token handshake
    var loginApiHolder by remember {
        mutableStateOf<Pair<app.mirrormere.android.data.api.MirrormereApi, String>?>(null)
    }

    fun normalizeUrl(raw: String): String {
        val trimmed = raw.trim().trimEnd('/')
        return if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
            trimmed
        } else {
            "https://$trimmed"
        }
    }

    suspend fun finishMintToken(
        api: app.mirrormere.android.data.api.MirrormereApi,
        csrf: String,
        url: String,
    ) {
        val deviceLabel = "${Build.MANUFACTURER} ${Build.MODEL} (Android)".trim()
        val minted = api.createDeviceToken(csrf, CreateTokenRequest(name = deviceLabel, scopes = "full"))
        prefs.serverUrl = url
        prefs.bearerToken = minted.token
        prefs.deviceTokenId = minted.id
        prefs.clearSecureStorageError()
        onConnected()
    }

    Box(
        contentAlignment = Alignment.Center,
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg)
            .statusBarsPadding()
            .navigationBarsPadding()
            .padding(20.dp),
    ) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            modifier = Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(16.dp))
                .background(MirrormereColors.BgElevated)
                .border(1.dp, MirrormereColors.Border, RoundedCornerShape(16.dp))
                .padding(22.dp)
                .verticalScroll(rememberScrollState()),
        ) {
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .size(52.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(MirrormereColors.Accent.copy(alpha = 0.16f))
                    .border(1.dp, MirrormereColors.Accent.copy(alpha = 0.4f), RoundedCornerShape(14.dp)),
            ) {
                Icon(
                    imageVector = Icons.Filled.AutoAwesome,
                    contentDescription = "Mirrormere",
                    tint = MirrormereColors.Accent,
                    modifier = Modifier.size(26.dp),
                )
            }

            Spacer(Modifier.height(12.dp))
            Text(
                text = "Mirrormere",
                fontSize = 22.sp,
                fontWeight = FontWeight.Bold,
                color = MirrormereColors.Fg,
            )
            Text(
                text = "Connect to your private photo library",
                fontSize = 13.sp,
                color = MirrormereColors.FgMuted,
            )

            Spacer(Modifier.height(16.dp))

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(
                    selected = mode == "password",
                    onClick = {
                        mode = "password"
                        error = null
                    },
                    label = { Text("Account + MFA") },
                    leadingIcon = { Icon(Icons.Filled.Lock, null, Modifier.size(16.dp)) },
                )
                FilterChip(
                    selected = mode == "token",
                    onClick = {
                        mode = "token"
                        error = null
                    },
                    label = { Text("Device Token") },
                    leadingIcon = { Icon(Icons.Filled.Key, null, Modifier.size(16.dp)) },
                )
            }

            Spacer(Modifier.height(14.dp))

            if (error != null) {
                Text(
                    text = error!!,
                    color = MirrormereColors.Danger,
                    fontSize = 12.sp,
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(8.dp))
                        .background(MirrormereColors.Danger.copy(alpha = 0.12f))
                        .padding(10.dp),
                )
                Spacer(Modifier.height(10.dp))
            }

            OutlinedTextField(
                value = serverUrl,
                onValueChange = { serverUrl = it },
                label = { Text("Server URL") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )

            Spacer(Modifier.height(10.dp))

            if (mode == "token") {
                OutlinedTextField(
                    value = manualToken,
                    onValueChange = { manualToken = it },
                    label = { Text("Device API Token (mmt_...)") },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    text = "Generate one in Settings -> Remote & Security on mirrormere.app.",
                    fontSize = 11.sp,
                    color = MirrormereColors.FgMuted,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(16.dp))
                Button(
                    enabled = !busy && manualToken.trim().length >= 16,
                    onClick = {
                        scope.launch {
                            busy = true
                            error = null
                            try {
                                val url = normalizeUrl(serverUrl)
                                val trimmedToken = manualToken.trim()
                                prefs.serverUrl = url
                                prefs.bearerToken = trimmedToken
                                prefs.deviceTokenId = null
                                val client = ApiClientFactory.buildOkHttpClient(prefs)
                                val api = ApiClientFactory.buildApi(url, client)
                                api.getCapabilities()
                                runCatching {
                                    val matchedId = api.listDeviceTokens().items
                                        .filter { !it.revoked && it.tokenPrefix.isNotBlank() && trimmedToken.startsWith(it.tokenPrefix) }
                                        .singleOrNull()
                                        ?.id
                                    if (matchedId != null) {
                                        prefs.deviceTokenId = matchedId
                                    }
                                }
                                prefs.clearSecureStorageError()
                                onConnected()
                            } catch (e: Exception) {
                                prefs.bearerToken = null
                                error = "Could not connect: ${e.message ?: e.javaClass.simpleName}"
                            } finally {
                                busy = false
                            }
                        }
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = MirrormereColors.Accent,
                        contentColor = Color(0xFF11121A),
                    ),
                    modifier = Modifier.fillMaxWidth().height(48.dp),
                ) {
                    if (busy) {
                        CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = Color(0xFF11121A))
                    } else {
                        Text("Connect with Token", fontWeight = FontWeight.SemiBold)
                    }
                }
            } else if (!mfaRequired) {
                OutlinedTextField(
                    value = username,
                    onValueChange = { username = it },
                    label = { Text("Username") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(10.dp))
                OutlinedTextField(
                    value = password,
                    onValueChange = { password = it },
                    label = { Text("Password") },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(16.dp))
                Button(
                    enabled = !busy && username.isNotBlank() && password.isNotBlank(),
                    onClick = {
                        scope.launch {
                            busy = true
                            error = null
                            try {
                                val url = normalizeUrl(serverUrl)
                                prefs.bearerToken = null
                                val client = ApiClientFactory.buildOkHttpClient(prefs, includeCookies = true)
                                val api = ApiClientFactory.buildApi(url, client)
                                val status = api.getAuthStatus()
                                if (status.readOnly) {
                                    error = "Home PC is offline (read-only standby). Use a Device Token to browse standby."
                                } else {
                                    val res = api.login(status.csrfToken, LoginRequest(username.trim(), password))
                                    if (res.mfaRequired) {
                                        loginApiHolder = api to status.csrfToken
                                        mfaRequired = true
                                    } else if (res.authenticated) {
                                        finishMintToken(api, status.csrfToken, url)
                                    }
                                }
                            } catch (e: Exception) {
                                error = "Sign-in failed: ${e.message ?: e.javaClass.simpleName}"
                            } finally {
                                busy = false
                            }
                        }
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = MirrormereColors.Accent,
                        contentColor = Color(0xFF11121A),
                    ),
                    modifier = Modifier.fillMaxWidth().height(48.dp),
                ) {
                    if (busy) {
                        CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = Color(0xFF11121A))
                    } else {
                        Text("Sign In & Pair Device", fontWeight = FontWeight.SemiBold)
                    }
                }
            } else {
                Text(
                    text = "Enter your 6-digit authenticator code or a recovery code:",
                    fontSize = 12.sp,
                    color = MirrormereColors.FgMuted,
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(
                    value = mfaCode,
                    onValueChange = { mfaCode = it },
                    label = { Text("Authenticator / Recovery Code") },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text),
                    modifier = Modifier.fillMaxWidth(),
                )
                Spacer(Modifier.height(14.dp))
                Button(
                    enabled = !busy && mfaCode.trim().length >= 6,
                    onClick = {
                        scope.launch {
                            busy = true
                            error = null
                            try {
                                val holder = loginApiHolder ?: throw IllegalStateException("Session expired")
                                val url = normalizeUrl(serverUrl)
                                holder.first.verifyMfa(holder.second, MfaVerifyRequest(mfaCode.trim()))
                                finishMintToken(holder.first, holder.second, url)
                            } catch (e: Exception) {
                                error = "MFA verification failed: ${e.message ?: e.javaClass.simpleName}"
                            } finally {
                                busy = false
                            }
                        }
                    },
                    colors = ButtonDefaults.buttonColors(
                        containerColor = MirrormereColors.Accent,
                        contentColor = Color(0xFF11121A),
                    ),
                    modifier = Modifier.fillMaxWidth().height(48.dp),
                ) {
                    if (busy) {
                        CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = Color(0xFF11121A))
                    } else {
                        Text("Verify & Pair Device", fontWeight = FontWeight.SemiBold)
                    }
                }
            }
        }
    }
}
