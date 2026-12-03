package org.droidlab.journey;
import android.app.Activity;
import android.os.Bundle;
import android.widget.*;
public class Main extends Activity {
    public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout view = new LinearLayout(this);
        view.setOrientation(1);
        TextView title = new TextView(this);
        title.setText("DroidLab welcome");
        EditText name = new EditText(this);
        name.setContentDescription("Name");
        name.setSingleLine(true);
        Button next = new Button(this);
        next.setText("Continue");
        view.addView(title); view.addView(name); view.addView(next);
        next.setOnClickListener(v -> {
            LinearLayout details = new LinearLayout(this);
            details.setOrientation(1);
            TextView result = new TextView(this);
            result.setText("Hello " + name.getText());
            Button done = new Button(this);
            done.setText("Confirm");
            done.setOnClickListener(w -> result.setText("Journey complete"));
            details.addView(result); details.addView(done);
            setContentView(details);
        });
        setContentView(view);
    }
}
