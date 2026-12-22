import React, { createContext, useContext, useState, useEffect, ReactNode, useCallback } from 'react';
import { Platform } from 'react-native';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { useQueryClient } from '@tanstack/react-query';
import api from '../services/api';
import { getDeviceInfo } from '../services/deviceId';
import { User, AuthResponse } from '../types';

// Simple storage abstraction that works on web and native
const storage = {
  getItem: async (key: string): Promise<string | null> => {
    if (Platform.OS === 'web') {
      return AsyncStorage.getItem(key);
    } else {
      const SecureStore = await import('expo-secure-store');
      return SecureStore.getItemAsync(key);
    }
  },
  setItem: async (key: string, value: string): Promise<void> => {
    if (Platform.OS === 'web') {
      await AsyncStorage.setItem(key, value);
    } else {
      const SecureStore = await import('expo-secure-store');
      await SecureStore.setItemAsync(key, value);
    }
  },
  deleteItem: async (key: string): Promise<void> => {
    if (Platform.OS === 'web') {
      await AsyncStorage.removeItem(key);
    } else {
      const SecureStore = await import('expo-secure-store');
      await SecureStore.deleteItemAsync(key);
    }
  },
};

interface AuthContextType {
  user: User | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  needsVerification: boolean;
  login: (email: string, password: string) => Promise<User>;
  register: (email: string, password: string, name: string) => Promise<User>;
  setVerifiedUser: (user: User) => void;
  logout: () => Promise<void>;
  updateProfile: (name: string) => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export const AuthProvider = ({ children }: { children: ReactNode }) => {
  const [user, setUser] = useState<User | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const queryClient = useQueryClient();

  useEffect(() => {
    checkAuthStatus();
  }, []);

  // Session revoked on the server (e.g. password changed on another device): sign out here too
  useEffect(() => {
    const id = api.interceptors.response.use(
      (response) => response,
      (error) => {
        if (error.response?.status === 401 && error.config?.headers?.Authorization) {
          setUser(null);
          queryClient.clear();
        }
        return Promise.reject(error);
      }
    );
    return () => api.interceptors.response.eject(id);
  }, [queryClient]);

  const checkAuthStatus = async () => {
    try {
      const token = await storage.getItem('access_token');
      if (token) {
        const response = await api.get('/auth/me');
        setUser(response.data);
      } else {
        // No token - ensure cache is clear for fresh start
        queryClient.clear();
      }
    } catch (error) {
      console.error('Auth check failed:', error);
      try {
        await storage.deleteItem('access_token');
      } catch (e) {
        // Ignore deletion errors
      }
      // Clear cache on auth failure
      queryClient.clear();
    } finally {
      setIsLoading(false);
    }
  };

  const login = async (email: string, password: string) => {
    try {
      // Clear any existing cache before login to ensure clean state
      queryClient.clear();
      
      // Get device info for device limit enforcement
      const deviceInfo = await getDeviceInfo();
      
      const response = await api.post<AuthResponse>('/auth/login', {
        email,
        password,
        ...deviceInfo,
      });
      await storage.setItem('access_token', response.data.access_token);
      setUser(response.data.user);
      return response.data.user;
    } catch (error: any) {
      // Handle device limit error specifically
      if (error.response?.data?.detail === 'DEVICE_LIMIT_REACHED') {
        throw new Error('DEVICE_LIMIT_REACHED');
      }
      throw new Error(error.response?.data?.detail || 'Login failed');
    }
  };

  const register = async (email: string, password: string, name: string) => {
    try {
      // Clear any existing cache before registration to ensure clean state
      queryClient.clear();
      
      // Get device info for device limit enforcement
      const deviceInfo = await getDeviceInfo();
      
      const response = await api.post<AuthResponse>('/auth/register', {
        email,
        password,
        name,
        ...deviceInfo,
      });
      await storage.setItem('access_token', response.data.access_token);
      setUser(response.data.user);
      return response.data.user;
    } catch (error: any) {
      throw new Error(error.response?.data?.detail || 'Registration failed');
    }
  };

  const logout = useCallback(async () => {
    try {
      await storage.deleteItem('access_token');
    } catch (e) {
      // Ignore deletion errors
    }
    
    // CRITICAL: Clear ALL cached data to prevent data leakage between users
    queryClient.clear();
    
    // Also clear AsyncStorage cache keys that might store user-specific data
    try {
      const keys = await AsyncStorage.getAllKeys();
      const userDataKeys = keys.filter(key => 
        key.startsWith('athlete_') || 
        key.startsWith('gps_') || 
        key.startsWith('wellness_') ||
        key.startsWith('assessment_') ||
        key.startsWith('team_') ||
        key.startsWith('dashboard_')
      );
      if (userDataKeys.length > 0) {
        await AsyncStorage.multiRemove(userDataKeys);
      }
    } catch (e) {
      // Ignore AsyncStorage errors
    }
    
    setUser(null);
  }, [queryClient]);

  const updateProfile = async (name: string) => {
    try {
      const response = await api.put('/auth/profile', { name });
      setUser(response.data);
    } catch (error: any) {
      throw new Error(error.response?.data?.detail || 'Failed to update profile');
    }
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        isLoading,
        // Only a confirmed email unlocks the app
        isAuthenticated: !!user && user.email_verified === true,
        needsVerification: !!user && user.email_verified !== true,
        login,
        register,
        setVerifiedUser: setUser,
        logout,
        updateProfile,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
};
