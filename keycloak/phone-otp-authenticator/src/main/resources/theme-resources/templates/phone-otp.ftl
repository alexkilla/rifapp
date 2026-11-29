<#import "template.ftl" as layout>
<#import "field.ftl" as field>
<#import "buttons.ftl" as buttons>
<@layout.registrationLayout displayMessage=true; section>
<!-- template: phone-otp.ftl -->
    <#if section="header">
        ${msg("phoneOtpTitle")}
    <#elseif section="form">
        <p>${msg("phoneOtpCodeIntro", phone!'')}</p>
        <form id="kc-otp-form" class="${properties.kcFormClass!}" action="${url.loginAction}" method="post">
            <@field.group name="code" label=msg("phoneOtpCodeLabel")>
                <span class="${properties.kcInputClass}">
                    <input id="code" name="code" type="text" inputmode="numeric" pattern="[0-9]*"
                           maxlength="${codeLength!6}" autocomplete="one-time-code" autofocus/>
                </span>
            </@field.group>
            <@buttons.actionGroup>
                <@buttons.button id="kc-verify" name="action" value="verify" label="phoneOtpVerify" />
            </@buttons.actionGroup>
            <@buttons.actionGroup horizontal=true>
                <@buttons.button id="kc-resend" name="action" value="resend" type="secondary" fullWidth=false label="phoneOtpResend" />
                <@buttons.button id="kc-change" name="action" value="change" type="link" fullWidth=false label="phoneOtpChangeNumber" />
            </@buttons.actionGroup>
        </form>
    </#if>
</@layout.registrationLayout>
