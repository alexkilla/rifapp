package app.rifapp.keycloak.phoneotp;

import static app.rifapp.keycloak.phoneotp.PhoneOtpAuthenticatorFactory.*;

import app.rifapp.keycloak.phoneotp.sender.OtpSendException;
import app.rifapp.keycloak.phoneotp.sender.OtpSender;
import jakarta.ws.rs.core.MultivaluedMap;
import jakarta.ws.rs.core.Response;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.util.HexFormat;
import java.util.Locale;
import java.util.Map;
import org.jboss.logging.Logger;
import org.keycloak.authentication.AuthenticationFlowContext;
import org.keycloak.authentication.AuthenticationFlowError;
import org.keycloak.authentication.Authenticator;
import org.keycloak.events.Errors;
import org.keycloak.forms.login.LoginFormsProvider;
import org.keycloak.models.AuthenticatorConfigModel;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.RealmModel;
import org.keycloak.models.UserModel;
import org.keycloak.protocol.oidc.OIDCLoginProtocol;
import org.keycloak.sessions.AuthenticationSessionModel;

/**
 * Two-step login: the user enters a phone number, receives a code, and enters it.
 * On success the user whose username is that number is signed in (and created first
 * when it does not exist yet and account creation is enabled).
 *
 * State lives in authentication-session notes, so it is bound to this one login
 * attempt in this one browser and is discarded when the attempt ends.
 */
public class PhoneOtpAuthenticator implements Authenticator {

    public static final String ATTR_PHONE = "phone_number";
    public static final String ATTR_PHONE_VERIFIED = "phone_number_verified";

    static final String FORM_PHONE = "phone-number.ftl";
    static final String FORM_CODE = "phone-otp.ftl";

    static final String NOTE_PHONE = "phone-otp.phone";
    static final String NOTE_CODE_HASH = "phone-otp.code-hash";
    static final String NOTE_EXPIRES = "phone-otp.expires";
    static final String NOTE_SENT_AT = "phone-otp.sent-at";
    static final String NOTE_ATTEMPTS = "phone-otp.attempts";

    private static final Logger LOG = Logger.getLogger(PhoneOtpAuthenticator.class);
    private static final SecureRandom RANDOM = new SecureRandom();

    private final OtpSender sender;

    public PhoneOtpAuthenticator(OtpSender sender) {
        this.sender = sender;
    }

    @Override
    public void authenticate(AuthenticationFlowContext context) {
        AuthenticationSessionModel auth = context.getAuthenticationSession();
        if (auth.getAuthNote(NOTE_CODE_HASH) != null) {
            context.challenge(codeForm(context, null));
            return;
        }
        // Prefill from ?login_hint=+57300... so a link can carry the number.
        String hint = auth.getClientNote(OIDCLoginProtocol.LOGIN_HINT_PARAM);
        String phone = PhoneNumbers.normalize(hint, setting(context, CONF_DEFAULT_COUNTRY_CODE, ""));
        context.challenge(phoneForm(context, phone, null));
    }

    @Override
    public void action(AuthenticationFlowContext context) {
        MultivaluedMap<String, String> form = context.getHttpRequest().getDecodedFormParameters();
        String action = form.getFirst("action");
        if (action == null) {
            action = context.getAuthenticationSession().getAuthNote(NOTE_CODE_HASH) == null ? "send" : "verify";
        }
        switch (action) {
            case "send" -> sendCode(context, form.getFirst("phone"));
            case "resend" -> resendCode(context);
            case "change" -> {
                clearNotes(context.getAuthenticationSession());
                context.challenge(phoneForm(context, null, null));
            }
            default -> verifyCode(context, form.getFirst("code"));
        }
    }

    private void sendCode(AuthenticationFlowContext context, String rawPhone) {
        String phone = PhoneNumbers.normalize(rawPhone, setting(context, CONF_DEFAULT_COUNTRY_CODE, ""));
        if (phone == null) {
            context.challenge(phoneForm(context, null, "phoneOtpInvalidNumber"));
            return;
        }
        if (!setting(context, CONF_CREATE_USERS, true) && findUser(context, phone) == null) {
            context.getEvent().detail(ATTR_PHONE, phone).error(Errors.USER_NOT_FOUND);
            context.challenge(phoneForm(context, phone, "phoneOtpUnknownNumber"));
            return;
        }
        UserModel existing = findUser(context, phone);
        if (existing != null && !existing.isEnabled()) {
            context.getEvent().user(existing).detail(ATTR_PHONE, phone).error(Errors.USER_DISABLED);
            context.challenge(phoneForm(context, phone, "phoneOtpAccountDisabled"));
            return;
        }
        if (!issueCode(context, phone)) {
            context.challenge(phoneForm(context, phone, "phoneOtpSendFailed"));
            return;
        }
        context.challenge(codeForm(context, null));
    }

    private void resendCode(AuthenticationFlowContext context) {
        AuthenticationSessionModel auth = context.getAuthenticationSession();
        String phone = auth.getAuthNote(NOTE_PHONE);
        if (phone == null) {
            context.challenge(phoneForm(context, null, null));
            return;
        }
        long wait = secondsUntilResend(context);
        if (wait > 0) {
            context.challenge(codeForm(context, "phoneOtpResendWait"));
            return;
        }
        if (!issueCode(context, phone)) {
            context.challenge(codeForm(context, "phoneOtpSendFailed"));
            return;
        }
        context.challenge(codeForm(context, "phoneOtpResent"));
    }

    private void verifyCode(AuthenticationFlowContext context, String rawCode) {
        AuthenticationSessionModel auth = context.getAuthenticationSession();
        String phone = auth.getAuthNote(NOTE_PHONE);
        String expectedHash = auth.getAuthNote(NOTE_CODE_HASH);
        if (phone == null || expectedHash == null) {
            context.challenge(phoneForm(context, null, null));
            return;
        }
        if (System.currentTimeMillis() > parseLong(auth.getAuthNote(NOTE_EXPIRES))) {
            clearCode(auth);
            context.getEvent().detail(ATTR_PHONE, phone).error(Errors.EXPIRED_CODE);
            context.challenge(phoneForm(context, phone, "phoneOtpExpired"));
            return;
        }
        String code = rawCode == null ? "" : rawCode.replaceAll("\\D", "");
        boolean matches = MessageDigest.isEqual(
                hash(phone, code).getBytes(StandardCharsets.US_ASCII),
                expectedHash.getBytes(StandardCharsets.US_ASCII));
        if (!matches) {
            int attempts = (int) parseLong(auth.getAuthNote(NOTE_ATTEMPTS)) + 1;
            auth.setAuthNote(NOTE_ATTEMPTS, Integer.toString(attempts));
            context.getEvent().detail(ATTR_PHONE, phone).error(Errors.INVALID_USER_CREDENTIALS);
            if (attempts >= setting(context, CONF_MAX_ATTEMPTS, 5)) {
                clearCode(auth);
                context.failureChallenge(AuthenticationFlowError.INVALID_CREDENTIALS,
                        phoneForm(context, phone, "phoneOtpTooManyAttempts"));
            } else {
                context.failureChallenge(AuthenticationFlowError.INVALID_CREDENTIALS,
                        codeForm(context, "phoneOtpWrongCode"));
            }
            return;
        }

        UserModel user = findUser(context, phone);
        if (user == null) {
            if (!setting(context, CONF_CREATE_USERS, true)) {
                context.challenge(phoneForm(context, phone, "phoneOtpUnknownNumber"));
                return;
            }
            user = createUser(context, phone);
        }
        if (!user.isEnabled()) {
            clearNotes(auth);
            context.getEvent().user(user).error(Errors.USER_DISABLED);
            context.challenge(phoneForm(context, phone, "phoneOtpAccountDisabled"));
            return;
        }
        user.setSingleAttribute(ATTR_PHONE, phone);
        user.setSingleAttribute(ATTR_PHONE_VERIFIED, "true");
        clearNotes(auth);
        context.setUser(user);
        context.success();
    }

    private boolean issueCode(AuthenticationFlowContext context, String phone) {
        int length = Math.max(4, Math.min(10, setting(context, CONF_CODE_LENGTH, 6)));
        int ttl = setting(context, CONF_TTL_SECONDS, 300);
        String code = randomDigits(length);
        Locale locale = context.getSession().getContext().resolveLocale(null);
        try {
            sender.send(phone, code, ttl, locale);
        } catch (OtpSendException | RuntimeException e) {
            LOG.warnf(e, "phone-otp: could not send code to %s", phone);
            return false;
        }
        AuthenticationSessionModel auth = context.getAuthenticationSession();
        long now = System.currentTimeMillis();
        auth.setAuthNote(NOTE_PHONE, phone);
        auth.setAuthNote(NOTE_CODE_HASH, hash(phone, code));
        auth.setAuthNote(NOTE_EXPIRES, Long.toString(now + ttl * 1000L));
        auth.setAuthNote(NOTE_SENT_AT, Long.toString(now));
        auth.setAuthNote(NOTE_ATTEMPTS, "0");
        return true;
    }

    private long secondsUntilResend(AuthenticationFlowContext context) {
        long sentAt = parseLong(context.getAuthenticationSession().getAuthNote(NOTE_SENT_AT));
        long cooldownMs = setting(context, CONF_RESEND_SECONDS, 30) * 1000L;
        long waitMs = sentAt + cooldownMs - System.currentTimeMillis();
        return waitMs <= 0 ? 0 : (waitMs + 999) / 1000;
    }

    private UserModel findUser(AuthenticationFlowContext context, String phone) {
        KeycloakSession session = context.getSession();
        RealmModel realm = context.getRealm();
        UserModel user = session.users().getUserByUsername(realm, phone);
        if (user != null) {
            return user;
        }
        return session.users().searchForUserByUserAttributeStream(realm, ATTR_PHONE, phone)
                .findFirst().orElse(null);
    }

    private UserModel createUser(AuthenticationFlowContext context, String phone) {
        UserModel user = context.getSession().users().addUser(context.getRealm(), phone);
        user.setEnabled(true);
        context.getEvent().clone().event(org.keycloak.events.EventType.REGISTER)
                .user(user).detail(ATTR_PHONE, phone).success();
        return user;
    }

    private Response phoneForm(AuthenticationFlowContext context, String phone, String error) {
        LoginFormsProvider form = context.form().setAttribute("phone", phone == null ? "" : phone);
        if (error != null) {
            form.setError(error);
        }
        return form.createForm(FORM_PHONE);
    }

    private Response codeForm(AuthenticationFlowContext context, String messageKey) {
        AuthenticationSessionModel auth = context.getAuthenticationSession();
        LoginFormsProvider form = context.form()
                .setAttribute("phone", auth.getAuthNote(NOTE_PHONE))
                .setAttribute("codeLength", setting(context, CONF_CODE_LENGTH, 6))
                .setAttribute("resendIn", secondsUntilResend(context));
        if ("phoneOtpResent".equals(messageKey)) {
            form.setSuccess(messageKey);
        } else if ("phoneOtpResendWait".equals(messageKey)) {
            form.setError(messageKey, secondsUntilResend(context));
        } else if (messageKey != null) {
            form.setError(messageKey);
        }
        return form.createForm(FORM_CODE);
    }

    private static void clearCode(AuthenticationSessionModel auth) {
        auth.removeAuthNote(NOTE_CODE_HASH);
        auth.removeAuthNote(NOTE_EXPIRES);
        auth.removeAuthNote(NOTE_ATTEMPTS);
    }

    private static void clearNotes(AuthenticationSessionModel auth) {
        clearCode(auth);
        auth.removeAuthNote(NOTE_PHONE);
        auth.removeAuthNote(NOTE_SENT_AT);
    }

    static String randomDigits(int length) {
        StringBuilder sb = new StringBuilder(length);
        for (int i = 0; i < length; i++) {
            sb.append(RANDOM.nextInt(10));
        }
        return sb.toString();
    }

    static String hash(String phone, String code) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest((phone + ":" + code).getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static long parseLong(String value) {
        try {
            return value == null ? 0 : Long.parseLong(value);
        } catch (NumberFormatException e) {
            return 0;
        }
    }

    private static Map<String, String> config(AuthenticationFlowContext context) {
        AuthenticatorConfigModel model = context.getAuthenticatorConfig();
        return model == null || model.getConfig() == null ? Map.of() : model.getConfig();
    }

    private static String setting(AuthenticationFlowContext context, String key, String fallback) {
        String v = config(context).get(key);
        return v == null || v.isBlank() ? fallback : v.trim();
    }

    private static int setting(AuthenticationFlowContext context, String key, int fallback) {
        try {
            return Integer.parseInt(setting(context, key, Integer.toString(fallback)));
        } catch (NumberFormatException e) {
            return fallback;
        }
    }

    private static boolean setting(AuthenticationFlowContext context, String key, boolean fallback) {
        return Boolean.parseBoolean(setting(context, key, Boolean.toString(fallback)));
    }

    @Override
    public boolean requiresUser() {
        return false;
    }

    @Override
    public boolean configuredFor(KeycloakSession session, RealmModel realm, UserModel user) {
        return true;
    }

    @Override
    public void setRequiredActions(KeycloakSession session, RealmModel realm, UserModel user) {
    }

    @Override
    public void close() {
    }
}
