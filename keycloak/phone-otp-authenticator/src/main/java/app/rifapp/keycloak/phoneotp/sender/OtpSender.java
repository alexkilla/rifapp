package app.rifapp.keycloak.phoneotp.sender;

import java.util.Locale;

/**
 * Delivers a one-time login code to a phone number.
 *
 * The authenticator generates and checks the code itself, so an implementation
 * only has to deliver it (WhatsApp template, SMS, ...). Add a new provider by
 * implementing this interface and registering it in {@link OtpSenders}.
 */
public interface OtpSender {

    /**
     * @param phoneNumber recipient in E.164 format, e.g. +573001234567
     * @param code        the code to deliver
     * @param ttlSeconds  how long the code stays valid, for the message text
     * @param locale      the user's locale, for the message text
     * @throws OtpSendException when the code could not be delivered
     */
    void send(String phoneNumber, String code, int ttlSeconds, Locale locale) throws OtpSendException;
}
