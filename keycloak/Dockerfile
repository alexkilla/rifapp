# Keycloak with the Rifapp phone OTP authenticator baked in.

FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src
COPY phone-otp-authenticator/pom.xml .
RUN mvn -B -q dependency:go-offline
COPY phone-otp-authenticator/src ./src
RUN mvn -B -q package

# Keep the tag in sync with keycloak.version in phone-otp-authenticator/pom.xml
FROM quay.io/keycloak/keycloak:26.8.2 AS keycloak-build
COPY --from=build /src/target/phone-otp-authenticator.jar /opt/keycloak/providers/
ENV KC_DB=postgres KC_HEALTH_ENABLED=true
RUN /opt/keycloak/bin/kc.sh build

FROM quay.io/keycloak/keycloak:26.8.2
COPY --from=keycloak-build /opt/keycloak/ /opt/keycloak/
COPY realm/ /opt/keycloak/data/import/
ENTRYPOINT ["/opt/keycloak/bin/kc.sh"]
