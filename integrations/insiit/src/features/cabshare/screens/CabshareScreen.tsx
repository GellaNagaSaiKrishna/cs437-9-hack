import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
    ActivityIndicator,
    Alert,
    RefreshControl,
    ScrollView,
    StatusBar,
    StyleSheet,
    Text,
    TouchableOpacity,
    View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useFocusEffect } from '@react-navigation/native';
import { Minus, Plus, ShieldCheck, Users, X } from 'lucide-react-native';

import { useTheme } from '@/core/theme';
import CalendarPicker, { parseDateString, toDateString } from '@shared/components/CalendarPicker';
import TimePicker, { parseTimeString } from '@shared/components/TimePicker';
import {
    CabProfile,
    CabRequest,
    CabshareSignInRequired,
    Direction,
    FREE_CANCEL_BEFORE_S,
    Place,
    cabshareErrorMessage,
    cabshareService,
} from '../services/cabshareService';

/**
 * Cabshare, backed by the Group 9 cab sharing service.
 *
 * Students post where they're going and one or more times they could leave. The
 * service groups them with students going the same way; nobody browses or picks
 * co-riders. Names and masked contacts appear only once everyone in the group has
 * accepted and departure is 15 minutes away. There is no fare or payment anywhere.
 */

const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "Mon 12 Nov, 6:30 PM" — built by hand so it doesn't depend on Intl support. */
const formatSlot = (seconds: number): string => {
    const d = new Date(seconds * 1000);
    const h = d.getHours();
    const hour12 = h % 12 === 0 ? 12 : h % 12;
    const minute = String(d.getMinutes()).padStart(2, '0');
    return `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}, ${hour12}:${minute} ${h >= 12 ? 'PM' : 'AM'}`;
};

/** Local date (`YYYY-MM-DD`) + time (`H:MM AM/PM`) → unix seconds, or null. */
const toSlot = (date: string, time: string): number | null => {
    const day = parseDateString(date);
    const parts = parseTimeString(time);
    if (!day || !parts) return null;
    const hours24 = (parts.hour % 12) + (parts.meridiem === 'PM' ? 12 : 0);
    day.setHours(hours24, parts.minute, 0, 0);
    return Math.floor(day.getTime() / 1000);
};

const STATE_LABEL: Record<CabRequest['state'], string> = {
    waiting: 'Looking for a group',
    grouped: 'In a group',
    cancelled: 'Cancelled',
};

export default function CabshareScreen() {
    const theme = useTheme();
    const { colors } = theme;
    const styles = useMemo(() => getStyles(theme), [theme]);

    const [places, setPlaces] = useState<Place[]>([]);
    const [profile, setProfile] = useState<CabProfile | null>(null);
    const [requests, setRequests] = useState<CabRequest[]>([]);
    const [loading, setLoading] = useState(true);
    const [refreshing, setRefreshing] = useState(false);
    const [needsSignIn, setNeedsSignIn] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [busyId, setBusyId] = useState<number | null>(null);

    // Post-a-trip form
    const [formOpen, setFormOpen] = useState(false);
    const [direction, setDirection] = useState<Direction>('from_campus');
    const [destination, setDestination] = useState<string | null>(null);
    const [date, setDate] = useState(toDateString(new Date()));
    const [time, setTime] = useState('');
    const [slots, setSlots] = useState<number[]>([]);
    const [suitcases, setSuitcases] = useState(0);
    const [handbags, setHandbags] = useState(0);
    const [submitting, setSubmitting] = useState(false);

    const placeName = useCallback(
        (id: string) => places.find((p) => p.id === id)?.name ?? id,
        [places],
    );

    const load = useCallback(async () => {
        setError(null);
        try {
            const [placeList, me, mine] = await Promise.all([
                cabshareService.places(),
                cabshareService.me(),
                cabshareService.myRequests(),
            ]);
            setPlaces(placeList);
            setProfile(me);
            setRequests(mine);
            setNeedsSignIn(false);
        } catch (e) {
            if (e instanceof CabshareSignInRequired) setNeedsSignIn(true);
            else setError(cabshareErrorMessage(e));
        } finally {
            setLoading(false);
            setRefreshing(false);
        }
    }, []);

    // Reload on every visit: group state changes on the server while you're away.
    useFocusEffect(
        useCallback(() => {
            load();
        }, [load]),
    );

    useEffect(() => {
        if (!formOpen) return;
        setSlots([]);
        setTime('');
        setError(null);
    }, [formOpen]);

    const replace = (updated: CabRequest) =>
        setRequests((prev) => prev.map((r) => (r.request === updated.request ? updated : r)));

    const addSlot = () => {
        const slot = toSlot(date, time);
        if (slot === null) {
            setError('Pick a date and a time first.');
            return;
        }
        if (slot <= Date.now() / 1000) {
            setError('That time has already passed.');
            return;
        }
        setError(null);
        setSlots((prev) => Array.from(new Set([...prev, slot])).sort((a, b) => a - b));
    };

    const submit = async () => {
        if (!destination) return setError('Pick where you are going.');
        if (slots.length === 0) return setError('Add at least one time you could leave.');
        setSubmitting(true);
        setError(null);
        try {
            const created = await cabshareService.post({
                destination,
                direction,
                slots,
                handbags,
                suitcases,
            });
            setRequests((prev) => [created, ...prev]);
            setFormOpen(false);
            setDestination(null);
            setSuitcases(0);
            setHandbags(0);
        } catch (e) {
            setError(cabshareErrorMessage(e));
        } finally {
            setSubmitting(false);
        }
    };

    const act = async (id: number, action: 'accept' | 'cancel') => {
        setBusyId(id);
        setError(null);
        try {
            replace(await cabshareService[action](id));
            if (action === 'cancel') setProfile(await cabshareService.me());
        } catch (e) {
            setError(cabshareErrorMessage(e));
        } finally {
            setBusyId(null);
        }
    };

    const confirmCancel = (r: CabRequest) => {
        const left = r.group ? r.group.departure - Date.now() / 1000 : Infinity;
        const costly = r.state === 'grouped' && left <= FREE_CANCEL_BEFORE_S;
        Alert.alert(
            'Cancel this trip?',
            costly
                ? 'Your group leaves in under 2 hours. Cancelling now lowers your credibility by 10, which affects who you are grouped with.'
                : 'Cancelling now is free.',
            [
                { text: 'Keep trip', style: 'cancel' },
                { text: 'Cancel trip', style: 'destructive', onPress: () => act(r.request, 'cancel') },
            ],
        );
    };

    const renderStepper = (label: string, value: number, onChange: (n: number) => void) => (
        <View style={styles.stepperRow}>
            <Text style={styles.label}>{label}</Text>
            <View style={styles.stepper}>
                <TouchableOpacity
                    style={styles.stepperButton}
                    onPress={() => onChange(Math.max(0, value - 1))}
                    accessibilityLabel={`Fewer ${label.toLowerCase()}`}
                >
                    <Minus size={16} color={colors.text} />
                </TouchableOpacity>
                <Text style={styles.stepperValue}>{value}</Text>
                <TouchableOpacity
                    style={styles.stepperButton}
                    onPress={() => onChange(Math.min(9, value + 1))}
                    accessibilityLabel={`More ${label.toLowerCase()}`}
                >
                    <Plus size={16} color={colors.text} />
                </TouchableOpacity>
            </View>
        </View>
    );

    const renderTrip = (r: CabRequest) => {
        const g = r.group;
        const busy = busyId === r.request;
        const canCancel = r.state === 'waiting' || (r.state === 'grouped' && !g?.fixed);
        return (
            <View key={r.request} style={styles.card}>
                <View style={styles.tripHeader}>
                    <Text style={styles.tripTitle} numberOfLines={1}>
                        {r.direction === 'from_campus' ? 'To ' : 'From '}
                        {placeName(r.destination)}
                    </Text>
                    <View
                        style={[
                            styles.badge,
                            r.state === 'grouped' && { backgroundColor: colors.success + '20' },
                            r.state === 'cancelled' && { backgroundColor: colors.border },
                        ]}
                    >
                        <Text
                            style={[
                                styles.badgeText,
                                r.state === 'grouped' && { color: colors.success },
                                r.state === 'cancelled' && { color: colors.textSecondary },
                            ]}
                        >
                            {STATE_LABEL[r.state]}
                        </Text>
                    </View>
                </View>

                {g ? (
                    <>
                        <Text style={styles.body}>Leaves {formatSlot(g.departure)}</Text>
                        <Text style={styles.muted}>
                            {g.riders} riders · {g.suitcases} suitcases · {g.handbags} handbags
                        </Text>
                        {g.revealed ? (
                            <View style={styles.partners}>
                                {g.partners.map((p) => (
                                    <View key={p.contact} style={styles.partner}>
                                        <Text style={styles.body}>{p.name}</Text>
                                        <Text style={styles.muted} selectable>
                                            {p.contact}
                                        </Text>
                                    </View>
                                ))}
                            </View>
                        ) : (
                            <Text style={styles.muted}>
                                {r.accepted
                                    ? g.everyone_accepted
                                        ? 'Everyone accepted. Names appear 15 minutes before departure.'
                                        : 'You accepted. Waiting for the others.'
                                    : 'Accept to confirm. Names appear 15 minutes before departure, once everyone accepts.'}
                            </Text>
                        )}
                    </>
                ) : (
                    <Text style={styles.muted}>
                        {r.slots.map(formatSlot).join('\n')}
                        {'\n'}
                        {r.suitcases} suitcases · {r.handbags} handbags
                    </Text>
                )}

                {(r.state === 'grouped' && !r.accepted) || canCancel ? (
                    <View style={styles.actions}>
                        {r.state === 'grouped' && !r.accepted && (
                            <TouchableOpacity
                                style={[styles.smallButton, styles.primaryButton]}
                                disabled={busy}
                                onPress={() => act(r.request, 'accept')}
                            >
                                <Text style={styles.primaryButtonText}>Accept this group</Text>
                            </TouchableOpacity>
                        )}
                        {canCancel && (
                            <TouchableOpacity
                                style={[styles.smallButton, styles.outlineButton]}
                                disabled={busy}
                                onPress={() => confirmCancel(r)}
                            >
                                <Text style={[styles.outlineButtonText, { color: colors.danger }]}>Cancel</Text>
                            </TouchableOpacity>
                        )}
                        {busy && <ActivityIndicator color={colors.primary} />}
                    </View>
                ) : null}
            </View>
        );
    };

    return (
        <>
            <StatusBar
                barStyle={theme.isDark ? 'light-content' : 'dark-content'}
                backgroundColor={colors.background}
            />
            <SafeAreaView style={styles.container} edges={['left', 'right']}>
                <ScrollView
                    contentContainerStyle={styles.content}
                    showsVerticalScrollIndicator={false}
                    keyboardShouldPersistTaps="handled"
                    refreshControl={
                        <RefreshControl
                            refreshing={refreshing}
                            onRefresh={() => {
                                setRefreshing(true);
                                load();
                            }}
                            tintColor={colors.primary}
                        />
                    }
                >
                    <View style={styles.heroCard}>
                        <Users size={32} color={colors.primary} style={{ marginBottom: 12 }} />
                        <Text style={styles.heroTitle}>Find ride buddies</Text>
                        <Text style={styles.heroSubtitle}>
                            Post where you're going and when you could leave. We'll group you with students
                            going the same way. Who you ride with stays private until 15 minutes before
                            departure.
                        </Text>
                    </View>

                    {loading ? (
                        <ActivityIndicator color={colors.primary} style={{ marginTop: 24 }} />
                    ) : needsSignIn ? (
                        <View style={styles.card}>
                            <Text style={styles.body}>
                                Cabshare needs your IITGN Google account. Sign out and sign back in with
                                Google (not as a guest) to use it.
                            </Text>
                        </View>
                    ) : (
                        <>
                            {profile && (
                                <View style={styles.scoreRow}>
                                    <ShieldCheck size={16} color={colors.primary} />
                                    <Text style={styles.muted}>Credibility {profile.score}</Text>
                                </View>
                            )}

                            {!!error && <Text style={styles.error}>{error}</Text>}

                            {!formOpen ? (
                                <TouchableOpacity
                                    style={[styles.bigButton, styles.primaryButton]}
                                    onPress={() => setFormOpen(true)}
                                >
                                    <Text style={styles.primaryButtonText}>Post a trip</Text>
                                </TouchableOpacity>
                            ) : (
                                <View style={styles.card}>
                                    <View style={styles.tripHeader}>
                                        <Text style={styles.tripTitle}>Post a trip</Text>
                                        <TouchableOpacity onPress={() => setFormOpen(false)} accessibilityLabel="Close">
                                            <X size={20} color={colors.textSecondary} />
                                        </TouchableOpacity>
                                    </View>

                                    <View style={styles.segment}>
                                        {(['from_campus', 'to_campus'] as Direction[]).map((d) => (
                                            <TouchableOpacity
                                                key={d}
                                                style={[styles.segmentItem, direction === d && styles.segmentActive]}
                                                onPress={() => setDirection(d)}
                                            >
                                                <Text
                                                    style={[
                                                        styles.segmentText,
                                                        direction === d && { color: colors.onPrimary },
                                                    ]}
                                                >
                                                    {d === 'from_campus' ? 'Leaving campus' : 'Coming back'}
                                                </Text>
                                            </TouchableOpacity>
                                        ))}
                                    </View>

                                    <Text style={styles.label}>
                                        {direction === 'from_campus' ? 'Going to' : 'Coming from'}
                                    </Text>
                                    <View style={styles.chips}>
                                        {places.map((p) => (
                                            <TouchableOpacity
                                                key={p.id}
                                                style={[styles.chip, destination === p.id && styles.chipActive]}
                                                onPress={() => setDestination(p.id)}
                                            >
                                                <Text
                                                    style={[
                                                        styles.chipText,
                                                        destination === p.id && { color: colors.onPrimary },
                                                    ]}
                                                >
                                                    {p.name}
                                                </Text>
                                            </TouchableOpacity>
                                        ))}
                                    </View>

                                    <Text style={styles.label}>Times you could leave</Text>
                                    <CalendarPicker value={date} onChange={setDate} minDate={new Date()} />
                                    <TimePicker value={time} onChange={setTime} />
                                    <TouchableOpacity style={[styles.smallButton, styles.outlineButton]} onPress={addSlot}>
                                        <Text style={styles.outlineButtonText}>Add this time</Text>
                                    </TouchableOpacity>
                                    {slots.map((s) => (
                                        <View key={s} style={styles.slotRow}>
                                            <Text style={styles.body}>{formatSlot(s)}</Text>
                                            <TouchableOpacity
                                                onPress={() => setSlots((prev) => prev.filter((x) => x !== s))}
                                                accessibilityLabel="Remove time"
                                            >
                                                <X size={16} color={colors.textSecondary} />
                                            </TouchableOpacity>
                                        </View>
                                    ))}

                                    {renderStepper('Suitcases', suitcases, setSuitcases)}
                                    {renderStepper('Handbags', handbags, setHandbags)}

                                    <TouchableOpacity
                                        style={[styles.bigButton, styles.primaryButton, submitting && { opacity: 0.6 }]}
                                        disabled={submitting}
                                        onPress={submit}
                                    >
                                        {submitting ? (
                                            <ActivityIndicator color={colors.onPrimary} />
                                        ) : (
                                            <Text style={styles.primaryButtonText}>Post trip</Text>
                                        )}
                                    </TouchableOpacity>
                                </View>
                            )}

                            <Text style={styles.sectionTitle}>Your trips</Text>
                            {requests.length === 0 ? (
                                <Text style={styles.muted}>No trips yet. Post one and we'll find you a group.</Text>
                            ) : (
                                requests.map(renderTrip)
                            )}
                        </>
                    )}
                </ScrollView>
            </SafeAreaView>
        </>
    );
}

const getStyles = ({ colors, spacing, radius }: any) =>
    StyleSheet.create({
        container: { flex: 1, backgroundColor: colors.background },
        content: {
            paddingHorizontal: spacing.lg,
            paddingTop: spacing.md,
            paddingBottom: 120,
            gap: spacing.md,
        },
        heroCard: {
            backgroundColor: colors.primary + '12',
            borderRadius: radius.lg,
            padding: spacing.lg,
            borderWidth: 1,
            borderColor: colors.primary + '20',
            alignItems: 'center',
        },
        heroTitle: { fontSize: 16, fontWeight: '700', color: colors.text, marginBottom: 8 },
        heroSubtitle: { color: colors.textSecondary, fontSize: 13, lineHeight: 18, textAlign: 'center' },
        card: {
            backgroundColor: colors.surface,
            borderRadius: radius.lg,
            borderWidth: 1,
            borderColor: colors.border,
            padding: spacing.lg,
            gap: spacing.sm,
        },
        sectionTitle: { fontSize: 15, fontWeight: '700', color: colors.text, marginTop: spacing.sm },
        tripHeader: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: spacing.sm },
        tripTitle: { flex: 1, fontSize: 15, fontWeight: '700', color: colors.text },
        body: { color: colors.text, fontSize: 14, lineHeight: 20 },
        muted: { color: colors.textSecondary, fontSize: 13, lineHeight: 19 },
        label: { color: colors.text, fontSize: 13, fontWeight: '600', marginTop: spacing.sm },
        error: { color: colors.danger, fontSize: 13 },
        scoreRow: { flexDirection: 'row', alignItems: 'center', gap: 6 },
        badge: {
            backgroundColor: colors.primary + '15',
            borderRadius: radius.round,
            paddingHorizontal: spacing.sm,
            paddingVertical: 4,
        },
        badgeText: { color: colors.primary, fontSize: 11, fontWeight: '700' },
        partners: { gap: spacing.sm, marginTop: spacing.xs },
        partner: {
            borderRadius: radius.md,
            backgroundColor: colors.background,
            padding: spacing.sm,
        },
        actions: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm, marginTop: spacing.xs },
        bigButton: { borderRadius: radius.lg, paddingVertical: spacing.md, alignItems: 'center' },
        smallButton: {
            borderRadius: radius.md,
            paddingVertical: spacing.sm,
            paddingHorizontal: spacing.md,
            alignItems: 'center',
        },
        primaryButton: { backgroundColor: colors.primary },
        primaryButtonText: { color: colors.onPrimary, fontSize: 14, fontWeight: '700' },
        outlineButton: { borderWidth: 1, borderColor: colors.border, backgroundColor: colors.surface },
        outlineButtonText: { color: colors.primary, fontSize: 14, fontWeight: '600' },
        segment: {
            flexDirection: 'row',
            borderRadius: radius.md,
            borderWidth: 1,
            borderColor: colors.border,
            overflow: 'hidden',
        },
        segmentItem: { flex: 1, paddingVertical: spacing.sm, alignItems: 'center' },
        segmentActive: { backgroundColor: colors.primary },
        segmentText: { color: colors.text, fontSize: 13, fontWeight: '600' },
        chips: { flexDirection: 'row', flexWrap: 'wrap', gap: spacing.xs },
        chip: {
            borderRadius: radius.round,
            borderWidth: 1,
            borderColor: colors.border,
            paddingHorizontal: spacing.md,
            paddingVertical: 6,
        },
        chipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
        chipText: { color: colors.text, fontSize: 13 },
        slotRow: {
            flexDirection: 'row',
            alignItems: 'center',
            justifyContent: 'space-between',
            paddingVertical: 4,
        },
        stepperRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between' },
        stepper: { flexDirection: 'row', alignItems: 'center', gap: spacing.sm },
        stepperButton: {
            width: 32,
            height: 32,
            borderRadius: 16,
            borderWidth: 1,
            borderColor: colors.border,
            alignItems: 'center',
            justifyContent: 'center',
        },
        stepperValue: { minWidth: 20, textAlign: 'center', color: colors.text, fontSize: 15, fontWeight: '600' },
    });
