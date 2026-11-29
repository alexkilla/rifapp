<#import "template.ftl" as layout>
<#import "field.ftl" as field>
<#import "buttons.ftl" as buttons>
<@layout.registrationLayout displayMessage=true; section>
<!-- template: phone-number.ftl -->
    <#if section="header">
        ${msg("phoneOtpTitle")}
    <#elseif section="form">
        <p>${msg("phoneOtpPhoneIntro")}</p>
        <form id="kc-phone-form" class="${properties.kcFormClass!}" action="${url.loginAction}" method="post"
              onsubmit="document.getElementById('kc-send').disabled = true; return true;">
            <input type="hidden" name="action" value="send">
            <@field.group name="phone" label=msg("phoneOtpPhoneLabel")>
                <span class="${properties.kcInputClass}">
                    <input id="phone" name="phone" value="${phone!''}" type="tel" inputmode="tel"
                           autocomplete="tel" autofocus placeholder="${msg('phoneOtpPhonePlaceholder')}"/>
                </span>
            </@field.group>
            <@buttons.actionGroup>
                <@buttons.button id="kc-send" label="phoneOtpSendCode" />
            </@buttons.actionGroup>
        </form>
        <#if social?? && social.providers?has_content>
            <p>${msg("phoneOtpOr")}</p>
            <#list social.providers as p>
                <@buttons.actionGroup>
                    <@buttons.buttonLink id="social-${p.alias}" href=p.loginUrl label="phoneOtpContinueWith" />
                </@buttons.actionGroup>
            </#list>
        </#if>
    </#if>
</@layout.registrationLayout>
