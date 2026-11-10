// src/features/cabshare/services/cabshareService.ts
//
// Client for the Group 9 campus cab sharing service
// (https://github.com/GellaNagaSaiKrishna/cs437-9-hack), which runs as its own
// backend, not inside insiit-backend-rust.
//
// Sign-in: that service only trusts a *Google* ID token from an IITGN Workspace
// account (it checks `hd` = iitgn.ac.in, which Firebase ID tokens do not carry).
// The user is already signed in to Google through authService, so we ask
// GoogleSignin for a fresh ID token silently, trade it for a cabshare session at
// POST /signin, and send that session as a Bearer header. A 401 (expired session,
// server restart) triggers one silent re-sign-in and a retry.
//
// This deliberately does NOT use the shared apiClient: that one attaches the
// Firebase ID token to every request, and there is no reason to hand it to a
// second backend.
//
// No fares, prices or payments exist in this API, by design.

import axios from 'axios';
import { GoogleSignin } from '@react-native-google-signin/google-signin';

import { nativeAuth } from '@/core/auth/firebase';

// Static `process.env.X` so Expo inlines it; presence is checked in checkEnv.ts.
export const CABSHARE_URL = (process.env.EXPO_PUBLIC_CABSHARE_API_URL as string).replace(/\/+$/, '');

export type Direction = 'from_campus' | 'to_campus';
export type RequestState = 'waiting' | 'grouped' | 'cancelled';

export interface Place {
    id: string;
    name: string;
    km_from_campus: number;
}

/** A co-rider, shown only after the reveal. `contact` is a masked relay handle. */
export interface Partner {
    name: string;
    contact: string;
}

export interface CabGroup {
    /** Unix seconds. */
    departure: number;
    riders: number;
    handbags: number;
    suitcases: number;
    everyone_accepted: boolean;
    /** Within 15 minutes of departure: the group no longer changes and cannot be cancelled. */
    fixed: boolean;
    /** Everyone accepted and the ride is within 15 minutes: partners are listed. */
    revealed: boolean;
    partners: Partner[];
}

/** Mirrors `Store.view` in app/store.py. */
export interface CabRequest {
    request: number;
    state: RequestState;
    destination: string;
    direction: Direction;
    /** Offered departure slots, unix seconds, ascending. */
    slots: number[];
    handbags: number;
    suitcases: number;
    accepted: boolean;
    group: CabGroup | null;
}

export interface CabProfile {
    email: string;
    name: string;
    /** Credibility; late cancelling lowers it. */
    score: number;
}

export interface NewCabRequest {
    destination: string;
    direction: Direction;
    /** Unix seconds; every one must be in the future. */
    slots: number[];
    handbags: number;
    suitcases: number;
}

/** Cancelling a grouped trip closer than this to departure costs credibility. */
export const FREE_CANCEL_BEFORE_S = 2 * 60 * 60;

/** The current InsIIT user can't use Cabshare (guest, or not signed in to Google). */
export class CabshareSignInRequired extends Error {
    constructor(message = 'Sign in with your IITGN Google account to use Cabshare.') {
        super(message);
        this.name = 'CabshareSignInRequired';
    }
}

const http = axios.create({
    baseURL: CABSHARE_URL,
    timeout: 12000,
    headers: { 'Content-Type': 'application/json' },
});

let session: string | null = null;
/** Which InsIIT account `session` belongs to, so a different user never inherits it. */
let sessionOwner: string | null = null;
let signingIn: Promise<string> | null = null;

const currentEmail = (): string | null => {
    const user = nativeAuth.currentUser;
    if (!user || user.isAnonymous || !user.email) return null;
    return user.email.toLowerCase();
};

async function googleIdToken(): Promise<string> {
    // Silent: the user already went through Google sign-in on the login screen.
    const result = await GoogleSignin.signInSilently();
    if (result.type !== 'success' || !result.data.idToken) {
        throw new CabshareSignInRequired();
    }
    return result.data.idToken;
}

function signIn(): Promise<string> {
    if (!signingIn) {
        signingIn = (async () => {
            const owner = currentEmail();
            if (!owner) throw new CabshareSignInRequired();
            const token = await googleIdToken();
            const { data } = await http.post<{ session: string }>('/signin', { token });
            session = data.session;
            sessionOwner = owner;
            return data.session;
        })().finally(() => {
            signingIn = null;
        });
    }
    return signingIn;
}

async function call<T>(method: 'get' | 'post', url: string, data?: unknown): Promise<T> {
    if (session && sessionOwner !== currentEmail()) {
        session = null;
        sessionOwner = null;
    }
    const send = (token: string) =>
        http.request<T>({ method, url, data, headers: { Authorization: `Bearer ${token}` } });

    const token = session ?? (await signIn());
    try {
        return (await send(token)).data;
    } catch (error) {
        if (axios.isAxiosError(error) && error.response?.status === 401) {
            session = null;
            return (await send(await signIn())).data;
        }
        throw error;
    }
}

/** A readable message for any error thrown by this service. */
export function cabshareErrorMessage(error: unknown): string {
    if (error instanceof CabshareSignInRequired) return error.message;
    if (axios.isAxiosError(error)) {
        const serverSays = (error.response?.data as { error?: unknown } | undefined)?.error;
        if (typeof serverSays === 'string' && serverSays) return serverSays;
        if (!error.response) return "Couldn't reach Cabshare. Check your connection and try again.";
    }
    return error instanceof Error ? error.message : 'Something went wrong.';
}

export const cabshareService = {
    /** Public: the fixed list of destinations (campus itself is not one). */
    places: async (): Promise<Place[]> => {
        const { data } = await http.get<{ places: Place[] }>('/places');
        return Array.isArray(data.places) ? data.places : [];
    },

    me: (): Promise<CabProfile> => call<CabProfile>('get', '/me'),

    /** Only ever the caller's own trips, newest first. */
    myRequests: async (): Promise<CabRequest[]> => {
        const data = await call<{ requests: CabRequest[] }>('get', '/requests');
        return Array.isArray(data.requests) ? data.requests : [];
    },

    post: (payload: NewCabRequest): Promise<CabRequest> =>
        call<CabRequest>('post', '/requests', payload),

    accept: (id: number): Promise<CabRequest> =>
        call<CabRequest>('post', `/requests/${id}/accept`, {}),

    cancel: (id: number): Promise<CabRequest> =>
        call<CabRequest>('post', `/requests/${id}/cancel`, {}),

    /** Ends the cabshare session. Call from authService.logout. Never throws. */
    signOut: async (): Promise<void> => {
        const token = session;
        session = null;
        sessionOwner = null;
        if (!token) return;
        try {
            await http.post('/signout', {}, { headers: { Authorization: `Bearer ${token}` } });
        } catch {
            // The server forgets sessions on restart anyway; nothing to recover.
        }
    },
};
