package org.nosignalmaps.app

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.util.TypedValue
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.camera.core.Camera
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.core.content.ContextCompat
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Full-screen offline CameraX + ZXing QR scanner Activity with rugged gloved-mode (`>= 56dp`)
 * Cancel and Torch controls. Zero Google Play Services or external network dependencies.
 */
class QrScannerActivity : AppCompatActivity() {

    private lateinit var previewView: PreviewView
    private lateinit var cameraExecutor: ExecutorService
    private var activeCamera: Camera? = null
    private var torchEnabled = false
    private val foundResult = AtomicBoolean(false)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        cameraExecutor = Executors.newSingleThreadExecutor()

        val root = FrameLayout(this).apply {
            setBackgroundColor(Color.parseColor("#111513"))
        }

        previewView = PreviewView(this).apply {
            layoutParams = FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
            )
            scaleType = PreviewView.ScaleType.FILL_CENTER
        }
        root.addView(previewView)

        val dp56 = dpToPx(56)
        val dp16 = dpToPx(16)
        val dp24 = dpToPx(24)

        val header = TextView(this).apply {
            text = "Scan NoSignalDrop QR"
            setTextColor(Color.parseColor("#F2EFE9"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 18f)
            gravity = Gravity.CENTER
            setBackgroundColor(Color.parseColor("#B3111513"))
            setPadding(dp16, dp24, dp16, dp16)
            layoutParams = FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP
            )
        }
        root.addView(header)

        // Centered scan reticle
        val reticleSize = dpToPx(240)
        val reticle = FrameLayout(this).apply {
            background = GradientDrawable().apply {
                setColor(Color.TRANSPARENT)
                setStroke(dpToPx(3), Color.parseColor("#E06D3B"))
                cornerRadius = dpToPx(12).toFloat()
            }
            layoutParams = FrameLayout.LayoutParams(reticleSize, reticleSize, Gravity.CENTER)
        }
        root.addView(reticle)

        // Rugged >= 56dp bottom control bar (Torch + Cancel)
        val controls = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            setBackgroundColor(Color.parseColor("#CC111513"))
            setPadding(dp16, dp16, dp16, dp24)
            layoutParams = FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM
            )
        }

        val torchBtn = Button(this).apply {
            text = "Torch Off"
            minHeight = dp56
            minimumHeight = dp56
            setTextColor(Color.parseColor("#F2EFE9"))
            setBackgroundColor(Color.parseColor("#2A332E"))
            layoutParams = LinearLayout.LayoutParams(0, dp56, 1f).apply {
                marginEnd = dp16 / 2
            }
            setOnClickListener {
                torchEnabled = !torchEnabled
                activeCamera?.cameraControl?.enableTorch(torchEnabled)
                text = if (torchEnabled) "Torch On" else "Torch Off"
            }
        }

        val cancelBtn = Button(this).apply {
            text = "Cancel"
            minHeight = dp56
            minimumHeight = dp56
            setTextColor(Color.parseColor("#111513"))
            setBackgroundColor(Color.parseColor("#E06D3B"))
            layoutParams = LinearLayout.LayoutParams(0, dp56, 1f).apply {
                marginStart = dp16 / 2
            }
            setOnClickListener {
                setResult(Activity.RESULT_CANCELED)
                finish()
            }
        }

        controls.addView(torchBtn)
        controls.addView(cancelBtn)
        root.addView(controls)
        setContentView(root)

        startCamera()
    }

    private fun startCamera() {
        val providerFuture = ProcessCameraProvider.getInstance(this)
        providerFuture.addListener(
            {
                val cameraProvider = runCatching { providerFuture.get() }.getOrNull() ?: run {
                    setResult(Activity.RESULT_CANCELED)
                    finish()
                    return@addListener
                }

                val preview = Preview.Builder().build().also {
                    it.setSurfaceProvider(previewView.surfaceProvider)
                }

                val analysis = ImageAnalysis.Builder()
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    .build()
                    .also { analyzer ->
                        analyzer.setAnalyzer(cameraExecutor) { proxy ->
                            analyzeFrame(proxy)
                        }
                    }

                runCatching {
                    cameraProvider.unbindAll()
                    activeCamera = cameraProvider.bindToLifecycle(
                        this,
                        CameraSelector.DEFAULT_BACK_CAMERA,
                        preview,
                        analysis
                    )
                }.onFailure {
                    setResult(Activity.RESULT_CANCELED)
                    finish()
                }
            },
            ContextCompat.getMainExecutor(this)
        )
    }

    private fun analyzeFrame(imageProxy: ImageProxy) {
        try {
            if (foundResult.get()) return
            val plane = imageProxy.planes.firstOrNull() ?: return
            val buf = plane.buffer
            val rowStride = plane.rowStride
            val width = imageProxy.width
            val height = imageProxy.height
            val yBytes = ByteArray(width * height)
            if (rowStride == width) {
                buf.get(yBytes, 0, yBytes.size)
            } else {
                val rowBuf = ByteArray(rowStride)
                for (r in 0 until height) {
                    val remaining = buf.remaining()
                    val toRead = minOf(rowStride, remaining)
                    if (toRead <= 0) break
                    buf.get(rowBuf, 0, toRead)
                    System.arraycopy(rowBuf, 0, yBytes, r * width, minOf(width, toRead))
                }
            }

            val decoded = NoSignalBarcodePlugin.OfflineQrCodec.decodeYuvLuminance(yBytes, width, height)
            if (!decoded.isNullOrBlank() && foundResult.compareAndSet(false, true)) {
                runOnUiThread {
                    val data = Intent().putExtra(EXTRA_QR_VALUE, decoded)
                    setResult(Activity.RESULT_OK, data)
                    finish()
                }
            }
        } finally {
            imageProxy.close()
        }
    }

    override fun onDestroy() {
        cameraExecutor.shutdown()
        super.onDestroy()
    }

    private fun dpToPx(dp: Int): Int =
        TypedValue.applyDimension(
            TypedValue.COMPLEX_UNIT_DIP,
            dp.toFloat(),
            resources.displayMetrics
        ).toInt()

    companion object {
        const val EXTRA_QR_VALUE = "nosignal_qr_raw_value"
    }
}
