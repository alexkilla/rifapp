package app.rifapp.keycloak.phoneotp.sender;

public class OtpSendException extends Exception {
    public OtpSendException(String message) {
        super(message);
    }

    public OtpSendException(String message, Throwable cause) {
        super(message, cause);
    }
}
