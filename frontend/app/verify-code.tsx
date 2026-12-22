import React, { useState, useMemo, useEffect, useRef } from 'react';
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  StyleSheet,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
  ActivityIndicator,
  Alert,
  Linking,
} from 'react-native';
import { useRouter, useLocalSearchParams } from 'expo-router';
import { Ionicons } from '@expo/vector-icons';
import { LinearGradient } from 'expo-linear-gradient';
import api from '../services/api';
import { useAuth } from '../contexts/AuthContext';
import { useLanguage } from '../contexts/LanguageContext';
import { useTheme } from '../contexts/ThemeContext';

const SUPPORT_EMAIL = 'contato@loadmanagerpro.com.br';
const RESEND_SECONDS = 60;

const TEXTS = {
  pt: {
    verifyTitle: 'Confirme seu e-mail',
    resetTitle: 'Nova senha',
    verifySubtitle: 'Enviamos um código de 6 dígitos para o seu e-mail. Digite-o abaixo para liberar o acesso.',
    resetSubtitle: 'Se o e-mail tiver conta, enviamos um código de 6 dígitos. Digite-o e escolha a nova senha.',
    code: 'Código de 6 dígitos',
    newPassword: 'Nova senha',
    confirmPassword: 'Confirmar nova senha',
    confirm: 'Confirmar',
    resetButton: 'Trocar senha',
    resend: 'Reenviar código',
    resendIn: 'Reenviar em',
    resent: 'Se possível, um novo código foi enviado.',
    invalidCode: 'Código inválido ou expirado. Peça um novo código se precisar.',
    tooMany: 'Muitos pedidos. Aguarde alguns minutos e tente de novo.',
    sendFailed: 'Não foi possível enviar o código agora. Tente de novo em instantes.',
    codeLength: 'Digite os 6 números do código.',
    passwordsDontMatch: 'As senhas não coincidem.',
    passwordMin: 'A senha precisa ter pelo menos 6 caracteres.',
    resetDone: 'Senha trocada. Todos os aparelhos foram desconectados. Entre com a nova senha.',
    support: 'Precisa de ajuda? Fale com o suporte:',
    otherAccount: 'Entrar com outra conta',
    error: 'Erro',
    success: 'Pronto',
  },
  en: {
    verifyTitle: 'Confirm your email',
    resetTitle: 'New password',
    verifySubtitle: 'We sent a 6-digit code to your email. Type it below to unlock access.',
    resetSubtitle: 'If the email has an account, we sent a 6-digit code. Type it and choose a new password.',
    code: '6-digit code',
    newPassword: 'New password',
    confirmPassword: 'Confirm new password',
    confirm: 'Confirm',
    resetButton: 'Change password',
    resend: 'Resend code',
    resendIn: 'Resend in',
    resent: 'If possible, a new code was sent.',
    invalidCode: 'Invalid or expired code. Request a new code if needed.',
    tooMany: 'Too many requests. Wait a few minutes and try again.',
    sendFailed: 'Could not send the code right now. Try again shortly.',
    codeLength: 'Type the 6 numbers of the code.',
    passwordsDontMatch: 'Passwords do not match.',
    passwordMin: 'Password must be at least 6 characters.',
    resetDone: 'Password changed. All devices were signed out. Sign in with the new password.',
    support: 'Need help? Contact support:',
    otherAccount: 'Sign in with another account',
    error: 'Error',
    success: 'Done',
  },
};

export default function VerifyCode() {
  const { colors } = useTheme();
  const styles = useMemo(() => createStyles(colors), [colors]);
  const { locale } = useLanguage();
  const tx = locale?.startsWith('pt') ? TEXTS.pt : TEXTS.en;
  const router = useRouter();
  const params = useLocalSearchParams<{ mode?: string; email?: string; sent?: string }>();
  const mode = params.mode === 'reset' ? 'reset' : 'verify';
  const resetEmail = typeof params.email === 'string' ? params.email : '';
  const { user, setVerifiedUser, logout } = useAuth();

  const [code, setCode] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [cooldown, setCooldown] = useState(mode === 'reset' || params.sent === '1' ? RESEND_SECONDS : 0);
  const autoSent = useRef(false);

  useEffect(() => {
    if (cooldown <= 0) return;
    const id = setTimeout(() => setCooldown((c) => c - 1), 1000);
    return () => clearTimeout(id);
  }, [cooldown]);

  const requestCode = async (silent: boolean) => {
    try {
      if (mode === 'reset') {
        await api.post('/auth/forgot-password', { email: resetEmail });
      } else {
        await api.post('/auth/send-verification-code');
      }
      setCooldown(RESEND_SECONDS);
      if (!silent) Alert.alert(tx.success, tx.resent);
    } catch (error: any) {
      if (silent) return;
      const st = error.response?.status;
      Alert.alert(tx.error, st === 429 ? tx.tooMany : tx.sendFailed);
    }
  };

  // Existing accounts arriving here from login get their code sent automatically
  useEffect(() => {
    if (mode === 'verify' && params.sent !== '1' && !autoSent.current) {
      autoSent.current = true;
      requestCode(true);
    }
  }, []);

  const handleSubmit = async () => {
    const clean = code.replace(/\D/g, '');
    if (clean.length !== 6) {
      Alert.alert(tx.error, tx.codeLength);
      return;
    }
    if (mode === 'reset') {
      if (newPassword.length < 6) {
        Alert.alert(tx.error, tx.passwordMin);
        return;
      }
      if (newPassword !== confirmPassword) {
        Alert.alert(tx.error, tx.passwordsDontMatch);
        return;
      }
    }

    setIsLoading(true);
    try {
      if (mode === 'reset') {
        await api.post('/auth/reset-password', { email: resetEmail, code: clean, new_password: newPassword });
        // Signed out everywhere, including this device
        await logout();
        Alert.alert(tx.success, tx.resetDone, [{ text: 'OK', onPress: () => router.replace('/login') }]);
        if (Platform.OS === 'web') router.replace('/login');
      } else {
        const response = await api.post('/auth/confirm-email', { code: clean });
        setVerifiedUser(response.data);
        router.replace('/(tabs)/athletes');
      }
    } catch (error: any) {
      const st = error.response?.status;
      Alert.alert(tx.error, st === 429 ? tx.tooMany : tx.invalidCode);
    } finally {
      setIsLoading(false);
    }
  };

  const handleOtherAccount = async () => {
    await logout();
    router.replace('/login');
  };

  const shownEmail = mode === 'reset' ? resetEmail : user?.email;

  return (
    <KeyboardAvoidingView style={styles.container} behavior={Platform.OS === 'ios' ? 'padding' : 'height'}>
      <LinearGradient colors={[colors.dark.secondary, colors.dark.primary]} style={styles.background}>
        <ScrollView contentContainerStyle={styles.scrollContent} keyboardShouldPersistTaps="handled">
          {mode === 'reset' && (
            <TouchableOpacity style={styles.backButton} onPress={() => router.back()} testID="verify-back-button">
              <Ionicons name="arrow-back" size={24} color={colors.accent.primary} />
            </TouchableOpacity>
          )}

          <View style={styles.header}>
            <View style={styles.iconGlow}>
              <LinearGradient colors={colors.gradients.primary} style={styles.iconGradient}>
                <Ionicons name={mode === 'reset' ? 'key' : 'mail-open'} size={40} color="#ffffff" />
              </LinearGradient>
            </View>
            <Text style={styles.title}>{mode === 'reset' ? tx.resetTitle : tx.verifyTitle}</Text>
            <Text style={styles.subtitle}>{mode === 'reset' ? tx.resetSubtitle : tx.verifySubtitle}</Text>
            {!!shownEmail && <Text style={styles.emailText} testID="verify-email-text">{shownEmail}</Text>}
            <View style={styles.spectralLine} />
          </View>

          <View style={styles.form}>
            <View style={[styles.inputContainer, styles.glowEffect]}>
              <Ionicons name="keypad-outline" size={20} color={colors.accent.primary} style={styles.inputIcon} />
              <TextInput
                style={[styles.input, styles.codeInput]}
                placeholder={tx.code}
                placeholderTextColor={colors.text.tertiary}
                value={code}
                onChangeText={(v) => setCode(v.replace(/\D/g, '').slice(0, 6))}
                keyboardType="number-pad"
                maxLength={6}
                autoComplete="one-time-code"
                textContentType="oneTimeCode"
                testID="verify-code-input"
              />
            </View>

            {mode === 'reset' && (
              <>
                <View style={[styles.inputContainer, styles.glowEffect]}>
                  <Ionicons name="lock-closed-outline" size={20} color={colors.accent.primary} style={styles.inputIcon} />
                  <TextInput
                    style={styles.input}
                    placeholder={tx.newPassword}
                    placeholderTextColor={colors.text.tertiary}
                    value={newPassword}
                    onChangeText={setNewPassword}
                    secureTextEntry
                    autoCapitalize="none"
                    testID="verify-new-password-input"
                  />
                </View>
                <View style={[styles.inputContainer, styles.glowEffect]}>
                  <Ionicons name="shield-checkmark-outline" size={20} color={colors.accent.primary} style={styles.inputIcon} />
                  <TextInput
                    style={styles.input}
                    placeholder={tx.confirmPassword}
                    placeholderTextColor={colors.text.tertiary}
                    value={confirmPassword}
                    onChangeText={setConfirmPassword}
                    secureTextEntry
                    autoCapitalize="none"
                    testID="verify-confirm-password-input"
                  />
                </View>
              </>
            )}

            <TouchableOpacity
              style={styles.button}
              onPress={handleSubmit}
              disabled={isLoading}
              activeOpacity={0.8}
              testID="verify-submit-button"
            >
              <LinearGradient colors={colors.gradients.primary} start={{ x: 0, y: 0 }} end={{ x: 1, y: 0 }} style={styles.buttonGradient}>
                {isLoading ? (
                  <ActivityIndicator color="#ffffff" />
                ) : (
                  <>
                    <Text style={styles.buttonText}>{mode === 'reset' ? tx.resetButton : tx.confirm}</Text>
                    <Ionicons name="checkmark" size={20} color="#ffffff" />
                  </>
                )}
              </LinearGradient>
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.linkButton}
              onPress={() => requestCode(false)}
              disabled={cooldown > 0}
              testID="verify-resend-button"
            >
              <Text style={[styles.linkText, cooldown > 0 && styles.linkDisabled]}>
                {cooldown > 0 ? `${tx.resendIn} ${cooldown}s` : tx.resend}
              </Text>
            </TouchableOpacity>

            <View style={styles.supportBox}>
              <Text style={styles.supportText}>{tx.support}</Text>
              <TouchableOpacity onPress={() => Linking.openURL(`mailto:${SUPPORT_EMAIL}`)} testID="verify-support-email">
                <Text style={styles.supportEmail}>{SUPPORT_EMAIL}</Text>
              </TouchableOpacity>
            </View>

            {mode === 'verify' && (
              <TouchableOpacity style={styles.linkButton} onPress={handleOtherAccount} testID="verify-other-account">
                <Text style={styles.secondaryText}>{tx.otherAccount}</Text>
              </TouchableOpacity>
            )}
          </View>
        </ScrollView>
      </LinearGradient>
    </KeyboardAvoidingView>
  );
}

const createStyles = (colors: any) => StyleSheet.create({
  container: { flex: 1 },
  background: { flex: 1 },
  scrollContent: { flexGrow: 1, justifyContent: 'center', padding: 24 },
  backButton: { position: 'absolute', top: 16, left: 0, padding: 8 },
  header: { alignItems: 'center', marginBottom: 32 },
  iconGlow: {
    marginBottom: 16,
    shadowColor: colors.accent.primary,
    shadowOffset: { width: 0, height: 0 },
    shadowOpacity: 0.8,
    shadowRadius: 30,
    elevation: 10,
  },
  iconGradient: { width: 80, height: 80, borderRadius: 40, justifyContent: 'center', alignItems: 'center' },
  title: { fontSize: 28, fontWeight: 'bold', color: colors.text.primary, marginBottom: 8, textAlign: 'center' },
  subtitle: { fontSize: 14, color: colors.text.secondary, textAlign: 'center', lineHeight: 20 },
  emailText: { fontSize: 14, fontWeight: '600', color: colors.accent.light, marginTop: 8 },
  spectralLine: {
    width: 60,
    height: 3,
    backgroundColor: colors.accent.blue,
    marginTop: 12,
    borderRadius: 2,
    shadowColor: colors.accent.blue,
    shadowOffset: { width: 0, height: 0 },
    shadowOpacity: 0.8,
    shadowRadius: 10,
  },
  form: { width: '100%' },
  inputContainer: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: colors.dark.card,
    borderRadius: 16,
    borderWidth: 1,
    borderColor: colors.border.default,
    marginBottom: 16,
    paddingHorizontal: 16,
  },
  glowEffect: {
    shadowColor: colors.accent.primary,
    shadowOffset: { width: 0, height: 0 },
    shadowOpacity: 0.2,
    shadowRadius: 10,
  },
  inputIcon: { marginRight: 12 },
  input: { flex: 1, height: 56, fontSize: 16, color: colors.text.primary },
  codeInput: { fontSize: 22, letterSpacing: 6, fontWeight: '700' },
  button: {
    borderRadius: 16,
    overflow: 'hidden',
    marginTop: 8,
    shadowColor: colors.accent.primary,
    shadowOffset: { width: 0, height: 8 },
    shadowOpacity: 0.5,
    shadowRadius: 16,
    elevation: 8,
  },
  buttonGradient: { height: 56, flexDirection: 'row', justifyContent: 'center', alignItems: 'center', gap: 8 },
  buttonText: { color: '#ffffff', fontSize: 18, fontWeight: 'bold', letterSpacing: 1 },
  linkButton: { marginTop: 20, alignItems: 'center', minHeight: 44, justifyContent: 'center' },
  linkText: { fontSize: 15, color: colors.accent.light, fontWeight: '700' },
  linkDisabled: { color: colors.text.tertiary },
  secondaryText: { fontSize: 14, color: colors.text.secondary },
  supportBox: {
    marginTop: 24,
    padding: 16,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border.default,
    backgroundColor: colors.dark.card,
    alignItems: 'center',
    gap: 4,
  },
  supportText: { fontSize: 13, color: colors.text.secondary, textAlign: 'center' },
  supportEmail: { fontSize: 14, color: colors.accent.light, fontWeight: '700', paddingVertical: 4 },
});
