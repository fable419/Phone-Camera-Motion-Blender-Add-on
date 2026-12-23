package com.phonecameramotion

import android.app.Activity
import android.graphics.Color
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Bundle
import android.os.SystemClock
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import java.net.HttpURLConnection
import java.net.URL
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.PI

class MainActivity : Activity(), SensorEventListener {
    private lateinit var sensorManager: SensorManager
    private lateinit var endpointInput: EditText
    private lateinit var keyInput: EditText
    private lateinit var statusText: TextView
    private lateinit var connectButton: Button
    private val networkExecutor = Executors.newSingleThreadExecutor()
    private val requestInFlight = AtomicBoolean(false)
    private var rotationSensor: Sensor? = null
    private var streaming = false
    private var lastSentAt = 0L
    private var endpoint = ""
    private var phoneKey = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        sensorManager = getSystemService(SENSOR_SERVICE) as SensorManager
        rotationSensor = sensorManager.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
        buildScreen()
    }

    private fun buildScreen() {
        val padding = (20 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(padding, padding, padding, padding)
            setBackgroundColor(Color.rgb(245, 246, 248))
        }

        root.addView(TextView(this).apply {
            text = "Phone Camera Motion"
            textSize = 24f
            setTextColor(Color.rgb(30, 35, 42))
        }, fullWidth())
        root.addView(TextView(this).apply {
            text = "Start the receiver in Blender, then enter its address and phone key."
            textSize = 15f
            setTextColor(Color.DKGRAY)
            setPadding(0, padding / 2, 0, padding / 2)
        }, fullWidth())

        endpointInput = EditText(this).apply {
            hint = "http://192.168.1.23:8765"
            setSingleLine(true)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            setTextColor(Color.BLACK)
        }
        root.addView(endpointInput, fullWidth())

        keyInput = EditText(this).apply {
            hint = "Phone key shown in Blender"
            setSingleLine(true)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            setTextColor(Color.BLACK)
        }
        root.addView(keyInput, fullWidth())

        connectButton = Button(this).apply {
            text = "Start Streaming"
            setOnClickListener {
                if (streaming) stopStreaming() else startStreaming()
            }
        }
        root.addView(connectButton, fullWidth())

        statusText = TextView(this).apply {
            textSize = 15f
            setTextColor(Color.rgb(45, 54, 65))
            setPadding(0, padding / 2, 0, 0)
            text = if (rotationSensor == null) {
                "This phone does not expose a rotation-vector sensor."
            } else {
                "Ready. Keep this screen open while streaming."
            }
        }
        root.addView(statusText, fullWidth())
        setContentView(root)
    }

    private fun fullWidth(): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)

    private fun startStreaming() {
        val rawEndpoint = endpointInput.text.toString().trim().trimEnd('/')
        val secret = keyInput.text.toString().trim()
        val parsed = try {
            URL(rawEndpoint)
        } catch (_: Exception) {
            showStatus("Enter the full receiver address from Blender.")
            return
        }
        if (parsed.protocol != "http" || parsed.host.isNullOrBlank() || parsed.port !in 1..65535) {
            showStatus("Use the full Blender address, including http:// and its port.")
            return
        }
        if (secret.isEmpty()) {
            showStatus("Enter the phone key shown in Blender.")
            return
        }
        val sensor = rotationSensor
        if (sensor == null) {
            showStatus("This phone does not have a usable rotation-vector sensor.")
            return
        }

        endpoint = "$rawEndpoint/motion"
        phoneKey = secret
        lastSentAt = 0L
        streaming = true
        connectButton.text = "Stop Streaming"
        endpointInput.isEnabled = false
        keyInput.isEnabled = false
        val registered = sensorManager.registerListener(this, sensor, SensorManager.SENSOR_DELAY_GAME)
        if (!registered) {
            streaming = false
            connectButton.text = "Start Streaming"
            endpointInput.isEnabled = true
            keyInput.isEnabled = true
            showStatus("Android could not start the rotation sensor.")
            return
        }
        showStatus("Streaming rotation to Blender. Hold the phone upright for best results.")
    }

    private fun stopStreaming() {
        streaming = false
        sensorManager.unregisterListener(this)
        endpoint = ""
        phoneKey = ""
        connectButton.text = "Start Streaming"
        endpointInput.isEnabled = true
        keyInput.isEnabled = true
        showStatus("Streaming stopped.")
    }

    override fun onSensorChanged(event: SensorEvent) {
        if (!streaming || event.sensor.type != Sensor.TYPE_ROTATION_VECTOR) return
        val now = SystemClock.elapsedRealtime()
        if (now - lastSentAt < 50 || !requestInFlight.compareAndSet(false, true)) return
        lastSentAt = now

        val matrix = FloatArray(9)
        val angles = FloatArray(3)
        SensorManager.getRotationMatrixFromVector(matrix, event.values)
        SensorManager.getOrientation(matrix, angles)
        val degrees = angles.map { (it * 180.0 / PI).toFloat() }
        val target = endpoint
        val secret = phoneKey
        networkExecutor.execute {
            try {
                postPose(target, secret, degrees)
            } catch (error: Exception) {
                val detail = error.message ?: error.javaClass.simpleName
                runOnUiThread {
                    if (streaming) showStatus("Could not reach Blender: $detail")
                }
            } finally {
                requestInFlight.set(false)
            }
        }
    }

    private fun postPose(target: String, secret: String, angles: List<Float>) {
        val formatted = angles.joinToString(",") {
            String.format(Locale.US, "%.5f", it)
        }
        val body = """{"key":"${escapeJson(secret)}","orientation":[$formatted]}"""
        val connection = URL(target).openConnection() as HttpURLConnection
        try {
            connection.requestMethod = "POST"
            connection.connectTimeout = 2000
            connection.readTimeout = 2000
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8")
            connection.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
            val status = connection.responseCode
            if (status != HttpURLConnection.HTTP_NO_CONTENT) {
                throw IllegalStateException("Blender returned HTTP $status")
            }
        } finally {
            connection.disconnect()
        }
    }

    private fun escapeJson(value: String): String = buildString {
        for (char in value) {
            when (char) {
                '\\' -> append("\\\\")
                '"' -> append("\\\"")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (char.code < 0x20) append("\\u%04x".format(char.code)) else append(char)
            }
        }
    }

    private fun showStatus(message: String) {
        statusText.text = message
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit

    override fun onPause() {
        if (streaming) stopStreaming()
        super.onPause()
    }

    override fun onDestroy() {
        networkExecutor.shutdownNow()
        super.onDestroy()
    }
}
