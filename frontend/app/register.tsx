import React, { useState, useMemo } from 'react';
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
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter } from 'expo-router';
import { useAuth } from '../contexts/AuthContext';
import { useLanguage } from '../contexts/LanguageContext';
import { Ionicons } from '@expo/vector-icons';
import { LinearGradient } from 'expo-linear-gradient';
import { colors } from '../constants/theme';
import { useTheme } from '../contexts/ThemeContext';

// Alert.alert does nothing on web: use the browser dialog there
const showAlert = (title: string, message: string) => {
  if (Platform.OS === 'web') {
    window.alert(`${title}\n\n${message}`);
  } else {
    Alert.alert(title, message);
  }
};

export default function Register() {
  const { colors } = useTheme();
  const styles = useMemo(() => createStyles(colors), [colors]);

  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [acceptedTerms, setAcceptedTerms] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const { register } = useAuth();
  const { t, locale } = useLanguage();
  const passwordRuleText = locale?.startsWith('pt')
    ? 'A senha precisa ter pelo menos 6 caracteres, com pelo menos uma letra e um número. Símbolos são opcionais.'
    : 'Password must have at least 6 characters, with at least one letter and one number. Symbols are optional.';
  const router = useRouter();

  const handleRegister = async () => {
    if (!name || !email || !password || !confirmPassword) {
      showAlert(t('common.error'), t('auth.fillAllFields'));
      return;
    }

    if (password !== confirmPassword) {
      showAlert(t('common.error'), t('auth.passwordsDoNotMatch'));
      return;
    }

    // Same rule as password reset: 6+ characters, at least one letter and one number
    if (password.length < 6 || !/[A-Za-zÀ-ÿ]/.test(password) || !/\d/.test(password)) {
      showAlert(t('common.error'), passwordRuleText);
      return;
    }

    if (!acceptedTerms) {
      showAlert(t('common.error'), t('auth.mustAcceptTerms'));
      return;
    }

    setIsLoading(true);
    try {
      await register(email, password, name);
      // The confirmation code was already emailed by the server
      router.replace('/verify-code?mode=verify');
    } catch (error: any) {
      // Generic answer: never tells whether the email already has an account
      showAlert(
        t('common.error'),
        error.message === 'WEAK_PASSWORD'
          ? passwordRuleText
          : error.message === 'REGISTRATION_FAILED'
          ? (locale?.startsWith('pt')
              ? 'Não foi possível criar a conta com esses dados. Se você já tem conta, use Entrar ou Esqueceu a senha.'
              : 'We could not create an account with these details. If you already have an account, use Login or Forgot password.')
          : error.message
      );
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
    >
      <LinearGradient
        colors={[colors.dark.secondary, colors.dark.primary]}
        style={styles.background}
      >
        <SafeAreaView edges={['top']} style={[styles.safeAreaTop, { pointerEvents: 'box-none' }]}>
          <TouchableOpacity
            style={styles.backButton}
            onPress={() => router.back()}
            hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}
            accessibilityRole="button"
            accessibilityLabel={t('common.back') || 'Voltar'}
            data-testid="register-back-button"
          >
            <Ionicons name="arrow-back" size={24} color={colors.accent.primary} />
          </TouchableOpacity>
        </SafeAreaView>
        <ScrollView
          contentContainerStyle={styles.scrollContent}
          keyboardShouldPersistTaps="handled"
        >
          <View style={styles.header}>
            <View style={styles.iconGlow}>
              <LinearGradient
                colors={colors.gradients.primary}
                style={styles.iconGradient}
              >
                <Ionicons name="person-add" size={40} color="#ffffff" />
              </LinearGradient>
            </View>
            <Text style={styles.title}>{t('auth.createAccount')}</Text>
            <Text style={styles.subtitle}>{t('auth.registerSubtitle')}</Text>
            <View style={styles.spectralLine} />
          </View>

          <View style={styles.form}>
            <View style={[styles.inputContainer, styles.glowEffect]}>
              <Ionicons name="person-outline" size={20} color={colors.accent.primary} style={styles.inputIcon} />
              <TextInput
                style={styles.input}
                placeholder={t('auth.fullName')}
                placeholderTextColor={colors.text.tertiary}
                value={name}
                onChangeText={setName}
                testID="register-name-input"
                autoCapitalize="words"
              />
            </View>

            <View style={[styles.inputContainer, styles.glowEffect]}>
              <Ionicons name="mail-outline" size={20} color={colors.accent.primary} style={styles.inputIcon} />
              <TextInput
                style={styles.input}
                placeholder={t('auth.email')}
                placeholderTextColor={colors.text.tertiary}
                value={email}
                onChangeText={setEmail}
                testID="register-email-input"
                keyboardType="email-address"
                autoCapitalize="none"
                autoComplete="email"
              />
            </View>

            <View style={[styles.inputContainer, styles.glowEffect]}>
              <Ionicons name="lock-closed-outline" size={20} color={colors.accent.primary} style={styles.inputIcon} />
              <TextInput
                style={styles.input}
                placeholder={t('auth.password')}
                placeholderTextColor={colors.text.tertiary}
                value={password}
                onChangeText={setPassword}
                testID="register-password-input"
                secureTextEntry
                autoCapitalize="none"
              />
            </View>

            <View style={[styles.inputContainer, styles.glowEffect]}>
              <Ionicons name="shield-checkmark-outline" size={20} color={colors.accent.primary} style={styles.inputIcon} />
              <TextInput
                style={styles.input}
                placeholder={t('auth.confirmPassword')}
                placeholderTextColor={colors.text.tertiary}
                value={confirmPassword}
                onChangeText={setConfirmPassword}
                testID="register-confirm-password-input"
                secureTextEntry
                autoCapitalize="none"
              />
            </View>

            {/* Terms and Privacy Checkbox */}
            <View style={styles.termsContainer}>
              <TouchableOpacity
                style={styles.checkbox}
                onPress={() => setAcceptedTerms(!acceptedTerms)}
                testID="register-terms-checkbox"
              >
                <Ionicons
                  name={acceptedTerms ? 'checkbox' : 'square-outline'}
                  size={24}
                  color={acceptedTerms ? colors.accent.primary : colors.text.tertiary}
                />
              </TouchableOpacity>
              <View style={styles.termsTextContainer}>
                <Text style={styles.termsText}>
                  {t('auth.acceptTerms')}{' '}
                  <Text style={styles.termsLink} onPress={() => router.push('/terms-of-use')}>
                    {t('auth.termsOfUse')}
                  </Text>
                  {' '}{t('auth.and')}{' '}
                  <Text style={styles.termsLink} onPress={() => router.push('/privacy-policy')}>
                    {t('auth.privacyPolicy')}
                  </Text>
                </Text>
              </View>
            </View>

            <TouchableOpacity
              style={[styles.button, !acceptedTerms && styles.buttonDisabled]}
              onPress={handleRegister}
              testID="register-submit-button"
              disabled={isLoading || !acceptedTerms}
              activeOpacity={0.8}
            >
              <LinearGradient
                colors={acceptedTerms ? colors.gradients.primary : [colors.text.disabled, colors.text.disabled]}
                start={{ x: 0, y: 0 }}
                end={{ x: 1, y: 0 }}
                style={styles.buttonGradient}
              >
                {isLoading ? (
                  <ActivityIndicator color="#ffffff" />
                ) : (
                  <Text style={styles.buttonText}>{t('auth.createAccount')}</Text>
                )}
              </LinearGradient>
            </TouchableOpacity>

            <TouchableOpacity
              style={styles.loginLink}
              onPress={() => router.back()}
            >
              <Text style={styles.loginText}>
                {t('auth.hasAccount')} <Text style={styles.loginTextBold}>{t('auth.login')}</Text>
              </Text>
            </TouchableOpacity>
          </View>
        </ScrollView>
      </LinearGradient>
    </KeyboardAvoidingView>
  );
}

const createStyles = (colors: any) => StyleSheet.create({
  container: {
    flex: 1,
  },
  background: {
    flex: 1,
  },
  scrollContent: {
    flexGrow: 1,
    justifyContent: 'center',
    padding: 24,
  },
  safeAreaTop: {
    backgroundColor: 'transparent',
    zIndex: 10,
  },
  backButton: {
    marginTop: 16,
    marginLeft: 16,
    width: 44,
    height: 44,
    borderRadius: 22,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: 'rgba(47, 182, 255, 0.10)',
  },
  header: {
    alignItems: 'center',
    marginBottom: 40,
  },
  iconGlow: {
    marginBottom: 16,
    shadowColor: colors.accent.primary,
    shadowOffset: { width: 0, height: 0 },
    shadowOpacity: 0.8,
    shadowRadius: 30,
    elevation: 10,
  },
  iconGradient: {
    width: 80,
    height: 80,
    borderRadius: 40,
    justifyContent: 'center',
    alignItems: 'center',
  },
  title: {
    fontSize: 28,
    fontWeight: 'bold',
    color: colors.text.primary,
    marginBottom: 8,
  },
  subtitle: {
    fontSize: 14,
    color: colors.accent.light,
    textAlign: 'center',
    fontWeight: '600',
    letterSpacing: 1,
  },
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
  form: {
    width: '100%',
  },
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
  inputIcon: {
    marginRight: 12,
  },
  input: {
    flex: 1,
    height: 56,
    fontSize: 16,
    color: colors.text.primary,
  },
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
  buttonGradient: {
    height: 56,
    justifyContent: 'center',
    alignItems: 'center',
  },
  buttonText: {
    color: '#ffffff',
    fontSize: 18,
    fontWeight: 'bold',
    letterSpacing: 1,
  },
  loginLink: {
    marginTop: 24,
    alignItems: 'center',
  },
  loginText: {
    fontSize: 14,
    color: colors.text.secondary,
  },
  loginTextBold: {
    color: colors.accent.light,
    fontWeight: '700',
  },
  termsContainer: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    marginVertical: 16,
    paddingHorizontal: 4,
  },
  checkbox: {
    padding: 4,
    marginRight: 12,
  },
  termsTextContainer: {
    flex: 1,
  },
  termsText: {
    fontSize: 13,
    color: colors.text.secondary,
    lineHeight: 20,
  },
  termsLink: {
    color: colors.accent.primary,
    fontWeight: '600',
  },
  buttonDisabled: {
    shadowOpacity: 0,
  },
});
