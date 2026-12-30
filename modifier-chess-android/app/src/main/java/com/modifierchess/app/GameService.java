package com.modifierchess.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.os.Build;
import android.os.IBinder;

import com.chaquo.python.Python;

/** Keeps the app running while a game is on, so switching apps doesn't drop the connection. */
public class GameService extends Service {
    private static final String CHANNEL = "game";

    @Override
    public int onStartCommand(Intent intent, int flags, int id) {
        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            getSystemService(NotificationManager.class).createNotificationChannel(
                    new NotificationChannel(CHANNEL, "Game in progress", NotificationManager.IMPORTANCE_LOW));
            b = new Notification.Builder(this, CHANNEL);
        } else {
            b = new Notification.Builder(this);
        }
        PendingIntent open = PendingIntent.getActivity(this, 0,
                new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        startForeground(1, b.setSmallIcon(R.drawable.ic_knight)
                .setContentTitle("Game in progress")
                .setContentText("Tap to return to the board.")
                .setContentIntent(open).setOngoing(true).build());
        return START_NOT_STICKY;
    }

    /** The player swiped the app away: leave the game and tidy up. */
    @Override
    public void onTaskRemoved(Intent root) {
        if (Python.isStarted())
            Python.getInstance().getModule("mobile").callAttr("call", "{\"cmd\":\"leave\"}");
        stopSelf();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
