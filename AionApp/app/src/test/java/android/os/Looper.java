package android.os;

/** JVM 测试以执行用例的线程作为主线程，不启动 Android 消息循环。 */
public final class Looper {
    private static final Thread MAIN_THREAD = Thread.currentThread();
    private static final Looper MAIN = new Looper();

    private Looper() {}

    public static Looper getMainLooper() { return MAIN; }
    public static Looper myLooper() {
        return Thread.currentThread() == MAIN_THREAD ? MAIN : null;
    }
}
