package app.rifapp.keycloak.phoneotp;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

class PhoneNumbersTest {

    @Test
    void keepsInternationalNumbers() {
        assertEquals("+573001234567", PhoneNumbers.normalize("+57 300 123 4567", null));
        assertEquals("+573001234567", PhoneNumbers.normalize("+57 (300) 123-4567", ""));
        assertEquals("+5215512345678", PhoneNumbers.normalize("0052 1 55 1234 5678", null));
    }

    @Test
    void appliesDefaultCountryCode() {
        assertEquals("+573001234567", PhoneNumbers.normalize("300 123 4567", "57"));
        assertEquals("+447911123456", PhoneNumbers.normalize("07911 123456", "+44"));
    }

    @Test
    void rejectsInvalidInput() {
        assertNull(PhoneNumbers.normalize(null, "57"));
        assertNull(PhoneNumbers.normalize("300 123 4567", null));
        assertNull(PhoneNumbers.normalize("+57 abc", null));
        assertNull(PhoneNumbers.normalize("+1234", null));
        assertNull(PhoneNumbers.normalize("+0123456789", null));
    }

    @Test
    void hashesAreBoundToThePhone() {
        assertNotEquals(PhoneOtpAuthenticator.hash("+571", "123456"), PhoneOtpAuthenticator.hash("+572", "123456"));
        assertEquals(6, PhoneOtpAuthenticator.randomDigits(6).length());
    }
}
