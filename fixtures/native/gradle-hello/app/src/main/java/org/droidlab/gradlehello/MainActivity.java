package org.droidlab.gradlehello;

import android.app.Activity;
import android.os.Bundle;
import android.widget.TextView;

public class MainActivity extends Activity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        TextView label = new TextView(this);
        label.setId(R.id.hello_message);
        label.setText("Gradle Hello");
        setContentView(label);
    }
}
