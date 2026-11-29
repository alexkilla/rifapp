package app.rifapp.keycloak.phoneotp.sender;

import java.util.Locale;
import org.jboss.logging.Logger;

/**
 * Development sender: writes the code to the Keycloak server log instead of
 * sending it. Never use in production, since anyone who can read the log can
 * sign in as any phone number.
 */
public class LogOtpSender implements OtpSender {

    private static final Logger LOG = Logger.getLogger(LogOtpSender.class);

    @Override
    public void send(String phoneNumber, String code, int ttlSeconds, Locale locale) {
        LOG.warnf("[phone-otp dev sender] Login code for %s: %s (valid %ds)", phoneNumber, code, ttlSeconds);
    }
}
