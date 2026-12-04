package net.lds.probe;

import android.app.Activity;
import android.content.SharedPreferences;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Bundle;
import android.text.Editable;
import android.text.TextWatcher;
import android.util.Log;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.Locale;

/** Logs what the guest really sees, so a test can compare it with what LDS set through the emulator console. */
public class MainActivity extends Activity implements SensorEventListener, LocationListener {
    static final String TAG = "LDSPROBE";
    private String last = "";

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        SharedPreferences prefs = getSharedPreferences("probe", MODE_PRIVATE);
        int launches = prefs.getInt("launches", 0) + 1;
        prefs.edit().putInt("launches", launches).commit();  // `pm clear` resets it: the test checks that
        Log.i(TAG, "launches=" + launches);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setBackgroundColor(0xFF00AA44);
        TextView view = new TextView(this);
        view.setText("LDS probe " + launches);
        view.setTextSize(48);
        layout.addView(view);
        EditText input = new EditText(this);  // focused, so `adb shell input text` types into it
        input.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int start, int count, int after) {}
            @Override public void onTextChanged(CharSequence s, int start, int before, int count) {}
            @Override public void afterTextChanged(Editable s) { Log.i(TAG, "text=[" + s + "]"); }
        });
        layout.addView(input);
        setContentView(layout);
        input.requestFocus();
        SensorManager sensors = (SensorManager) getSystemService(SENSOR_SERVICE);
        Sensor accel = sensors.getDefaultSensor(Sensor.TYPE_ACCELEROMETER);
        if (accel != null) sensors.registerListener(this, accel, SensorManager.SENSOR_DELAY_NORMAL);
        try {
            ((LocationManager) getSystemService(LOCATION_SERVICE))
                    .requestLocationUpdates(LocationManager.GPS_PROVIDER, 0, 0f, this);
        } catch (SecurityException e) {
            Log.w(TAG, "no location permission");
        }
    }

    @Override
    protected void onDestroy() {
        ((SensorManager) getSystemService(SENSOR_SERVICE)).unregisterListener(this);
        ((LocationManager) getSystemService(LOCATION_SERVICE)).removeUpdates(this);
        super.onDestroy();
    }

    @Override
    public void onSensorChanged(SensorEvent e) {
        String line = String.format(Locale.ROOT, "acceleration %.2f %.2f %.2f", e.values[0], e.values[1], e.values[2]);
        if (!line.equals(last)) {  // log changes only: the sensor fires continuously
            last = line;
            Log.i(TAG, line);
        }
    }

    @Override
    public void onAccuracyChanged(Sensor sensor, int accuracy) {}

    @Override
    public void onLocationChanged(Location l) {
        Log.i(TAG, String.format(Locale.ROOT, "location %.5f %.5f", l.getLatitude(), l.getLongitude()));
    }

    @Override
    public void onStatusChanged(String provider, int status, Bundle extras) {}

    @Override
    public void onProviderEnabled(String provider) {}

    @Override
    public void onProviderDisabled(String provider) {}
}
