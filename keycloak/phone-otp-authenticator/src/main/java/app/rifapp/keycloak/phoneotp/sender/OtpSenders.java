package app.rifapp.keycloak.phoneotp.sender;

import java.util.Locale;

/** Picks the {@link OtpSender} named by the PHONE_OTP_SENDER environment variable. */
public final class OtpSenders {

    public static final String ENV_VAR = "PHONE_OTP_SENDER";
    public static final String LOG = "log";

    private OtpSenders() {
    }

    public static OtpSender fromEnvironment() {
        String name = System.getenv(ENV_VAR);
        return byName(name == null || name.isBlank() ? LOG : name);
    }

    public static OtpSender byName(String name) {
        switch (name.trim().toLowerCase(Locale.ROOT)) {
            case LOG:
                return new LogOtpSender();
            // Add real providers here, e.g. case "twilio": return new TwilioOtpSender(...);
            default:
                throw new IllegalArgumentException("Unknown " + ENV_VAR + " value: " + name);
        }
    }
}
