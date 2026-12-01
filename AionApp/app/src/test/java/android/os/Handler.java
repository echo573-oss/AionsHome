package android.os;

import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.Set;

/** 单测立即派发普通回调；延时重试只排队，不能抢跑被测状态。 */
public class Handler {
    private final Set<Runnable> delayed = Collections.synchronizedSet(
            Collections.newSetFromMap(new IdentityHashMap<>()));

    public Handler(Looper looper) {}

    public boolean post(Runnable action) {
        action.run();
        return true;
    }

    public boolean postDelayed(Runnable action, long delayMillis) {
        delayed.add(action);
        return true;
    }

    public void removeCallbacks(Runnable action) { delayed.remove(action); }
}
