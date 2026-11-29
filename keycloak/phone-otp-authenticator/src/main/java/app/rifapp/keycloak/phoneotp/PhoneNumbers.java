package app.rifapp.keycloak.phoneotp;

import java.util.regex.Pattern;

/** Normalizes user input to E.164 (+ followed by 8 to 15 digits). */
public final class PhoneNumbers {

    private static final Pattern E164 = Pattern.compile("^\\+[1-9]\\d{7,14}$");
    private static final Pattern SEPARATORS = Pattern.compile("[\\s().\\-]");

    private PhoneNumbers() {
    }

    /**
     * @param input              what the user typed, e.g. "300 123 4567" or "+57 300-123-4567"
     * @param defaultCountryCode digits of the country code used when the input has no
     *                           international prefix, e.g. "57"; may be null or blank
     * @return the number in E.164 format, or null when it is not a valid number
     */
    public static String normalize(String input, String defaultCountryCode) {
        if (input == null) {
            return null;
        }
        String s = SEPARATORS.matcher(input.trim()).replaceAll("");
        if (s.startsWith("00")) {
            s = "+" + s.substring(2);
        }
        if (!s.startsWith("+")) {
            String cc = defaultCountryCode == null ? "" : defaultCountryCode.replaceAll("\\D", "");
            if (cc.isEmpty()) {
                return null;
            }
            // Drop a national trunk prefix ("0" in many countries).
            s = "+" + cc + s.replaceFirst("^0+", "");
        }
        return E164.matcher(s).matches() ? s : null;
    }
}
