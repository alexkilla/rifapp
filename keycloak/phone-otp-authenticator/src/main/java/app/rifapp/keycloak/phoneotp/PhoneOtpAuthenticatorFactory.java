package app.rifapp.keycloak.phoneotp;

import app.rifapp.keycloak.phoneotp.sender.OtpSender;
import app.rifapp.keycloak.phoneotp.sender.OtpSenders;
import java.util.List;
import org.jboss.logging.Logger;
import org.keycloak.Config;
import org.keycloak.authentication.Authenticator;
import org.keycloak.authentication.AuthenticatorFactory;
import org.keycloak.models.AuthenticationExecutionModel.Requirement;
import org.keycloak.models.KeycloakSession;
import org.keycloak.models.KeycloakSessionFactory;
import org.keycloak.provider.ProviderConfigProperty;
import org.keycloak.provider.ProviderConfigurationBuilder;

public class PhoneOtpAuthenticatorFactory implements AuthenticatorFactory {

    public static final String PROVIDER_ID = "phone-otp";

    public static final String CONF_DEFAULT_COUNTRY_CODE = "defaultCountryCode";
    public static final String CONF_CODE_LENGTH = "codeLength";
    public static final String CONF_TTL_SECONDS = "ttlSeconds";
    public static final String CONF_MAX_ATTEMPTS = "maxAttempts";
    public static final String CONF_RESEND_SECONDS = "resendCooldownSeconds";
    public static final String CONF_CREATE_USERS = "createUsers";

    private static final Logger LOG = Logger.getLogger(PhoneOtpAuthenticatorFactory.class);

    private OtpSender sender;

    @Override
    public String getId() {
        return PROVIDER_ID;
    }

    @Override
    public String getDisplayType() {
        return "Phone number OTP";
    }

    @Override
    public String getHelpText() {
        return "Signs the user in with a one-time code sent to their phone number. "
                + "Creates an account for new numbers when enabled.";
    }

    @Override
    public String getReferenceCategory() {
        return "otp";
    }

    @Override
    public boolean isConfigurable() {
        return true;
    }

    @Override
    public boolean isUserSetupAllowed() {
        return false;
    }

    @Override
    public Requirement[] getRequirementChoices() {
        return new Requirement[] {Requirement.REQUIRED, Requirement.ALTERNATIVE, Requirement.DISABLED};
    }

    @Override
    public List<ProviderConfigProperty> getConfigProperties() {
        return ProviderConfigurationBuilder.create()
                .property().name(CONF_DEFAULT_COUNTRY_CODE).label("Default country code")
                .helpText("Digits only, e.g. 57. Used when the user types a number without +.")
                .type(ProviderConfigProperty.STRING_TYPE).defaultValue("").add()
                .property().name(CONF_CODE_LENGTH).label("Code length")
                .type(ProviderConfigProperty.STRING_TYPE).defaultValue("6").add()
                .property().name(CONF_TTL_SECONDS).label("Code lifetime (seconds)")
                .type(ProviderConfigProperty.STRING_TYPE).defaultValue("300").add()
                .property().name(CONF_MAX_ATTEMPTS).label("Wrong codes allowed")
                .helpText("After this many wrong codes the user must request a new code.")
                .type(ProviderConfigProperty.STRING_TYPE).defaultValue("5").add()
                .property().name(CONF_RESEND_SECONDS).label("Resend cooldown (seconds)")
                .type(ProviderConfigProperty.STRING_TYPE).defaultValue("30").add()
                .property().name(CONF_CREATE_USERS).label("Create accounts for new numbers")
                .type(ProviderConfigProperty.BOOLEAN_TYPE).defaultValue("true").add()
                .build();
    }

    @Override
    public Authenticator create(KeycloakSession session) {
        return new PhoneOtpAuthenticator(sender);
    }

    @Override
    public void init(Config.Scope config) {
        sender = OtpSenders.fromEnvironment();
        LOG.infof("phone-otp authenticator using sender %s", sender.getClass().getSimpleName());
        if (sender instanceof app.rifapp.keycloak.phoneotp.sender.LogOtpSender) {
            LOG.warn("phone-otp: the dev log sender is active. Login codes are written to the log. "
                    + "Do not use this in production.");
        }
    }

    @Override
    public void postInit(KeycloakSessionFactory factory) {
    }

    @Override
    public void close() {
    }
}
