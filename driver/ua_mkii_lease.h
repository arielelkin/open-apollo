/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_core.c. The strip pair owns the confirmed mask. This
 * lease covers the longer interval from possible publication to proof.
 * Only the writer and withdrawal work own PID references. Neither the
 * timer nor STOP waits on a writer, touches PCI or cancels work.
 */
static int ua_mkii_send_withdraw(struct ua_device *ua, u64 until);

static void ua_mkii_lease_changed_locked(struct ua_device *ua)
{
	ua->lease.revision++;
}

static u64 ua_mkii_lease_revision_locked(struct ua_device *ua)
{
	return ua->lease.revision;
}

static bool ua_mkii_lease_enabled_locked(struct ua_device *ua)
{
	return ua->lease.owner != NULL;
}

/* STOP and teardown close admission but leave a running transport
 * available for proof. Loss of the device or the transport never does.
 */
static bool ua_mkii_lease_live_locked(struct ua_device *ua)
{
	struct ua_audio *a = &ua->audio;

	return !atomic_read(&ua->shutdown) && !ua->removed && !READ_ONCE(ua->mkii_pcm_failed) &&
		ua->dsps_connected && a->connected && a->transport_running && a->transport_gen == 1 &&
		READ_ONCE(a->dsp_service_running) && !a->ax_fault_latch;
}

static bool ua_mkii_lease_closed_locked(struct ua_device *ua)
{
	return ua->lease.detaching || ua->lease.sealed || ua->lease.failed;
}

/* PCM can restart after a proven zero even though first STOP permanently
 * retires CARD writes for this probe.
 */
bool ua_mkii_lease_blocked_locked(struct ua_device *ua)
{
	return ua_mkii_lease_closed_locked(ua) || ua_mkii_lease_enabled_locked(ua);
}

bool ua_mkii_lease_blocked(struct ua_device *ua)
{
	unsigned long flags;
	bool blocked;

	if (!mkii_direct)
		return false;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	blocked = ua_mkii_lease_blocked_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	return blocked;
}

static bool ua_mkii_lease_available_locked(struct ua_device *ua)
{
	return !ua_mkii_lease_closed_locked(ua) && !ua->audio.mkii_mute_stopped &&
		!ua->lease.queued && !atomic_read(&ua->shutdown) &&
		(!ua->lease.owner || ktime_get_boottime_ns() < ua->lease.expires);
}

/* Never extend on a second ON. Bind the actual issuing process, not the
 * opener, its numeric PID or a control-file pointer.
 */
static bool ua_mkii_lease_arm_locked(struct ua_device *ua, u64 expires, bool renew)
{
	struct ua_mkii_lease *l = &ua->lease;
	struct pid *actor = task_tgid(current);

	if (!mkii_direct || !ua_mkii_lease_live_locked(ua) ||
	    ktime_get_boottime_ns() >= expires || !ua_mkii_lease_available_locked(ua))
		return false;
	if (l->owner) {
		if (l->owner != actor)
			return false;
		if (!renew)
			return true;
		if (expires <= l->expires)
			return false;
	} else {
		if (renew)
			return false;
		l->owner = get_pid(actor);
	}
	l->expires = expires;
	hrtimer_start(&l->timer, ns_to_ktime(expires), HRTIMER_MODE_ABS_SOFT);
	return true;
}

/* A callback that races OFF or renewal rechecks the current lease. A
 * queued worker retains ownership even if OFF already reached zero.
 */
static void ua_mkii_lease_empty_locked(struct ua_device *ua)
{
	struct ua_mkii_lease *l = &ua->lease;

	if (!l->queued && l->owner) {
		put_pid(l->owner);
		l->owner = NULL;
		l->expires = 0;
	}
}

/* One absolute proof budget includes scheduler delay, waiting for the
 * current writer and withdrawing both channels.
 */
static u64 ua_mkii_lease_until_locked(struct ua_device *ua)
{
	return ua->lease.owner ? ua->lease.expires + 2 * NSEC_PER_SEC : 0;
}

void ua_mkii_lease_retire_locked(struct ua_device *ua)
{
	struct ua_mkii_lease *l = &ua->lease;

	if (!l->owner || l->queued)
		return;
	l->expires = min(l->expires, ktime_get_boottime_ns());
	l->queued = true;
	ua_mkii_lease_changed_locked(ua);
	schedule_work(&l->work);
}

static enum hrtimer_restart ua_mkii_lease_expire(struct hrtimer *timer)
{
	struct ua_device *ua = container_of(timer, struct ua_device, lease.timer);
	unsigned long flags;

	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	if (ktime_get_boottime_ns() >= ua->lease.expires)
		ua_mkii_lease_retire_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	return HRTIMER_NORESTART;
}

static void ua_mkii_lease_work(struct work_struct *work)
{
	struct ua_device *ua = container_of(work, struct ua_device, lease.work);
	unsigned long flags;
	u64 until;
	int ret = -ENODEV;

	/* The host exists before arming and outlives the final join. */
	down_read(&ua->ioctl_sem);
	mutex_lock(&ua->host->mutex);
	mutex_lock(&ua->lock);
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	until = ua_mkii_lease_until_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	if (!ua->removed && !atomic_read(&ua->shutdown))
		ret = ua_mkii_send_withdraw(ua, until);
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	ua->lease.failed = !!ret;
	ua->lease.queued = false;
	ua_mkii_lease_empty_locked(ua);
	ua_mkii_lease_changed_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	mutex_unlock(&ua->lock);
	mutex_unlock(&ua->host->mutex);
	up_read(&ua->ioctl_sem);
	if (ret)
		dev_err(&ua->pdev->dev, "Twin MkII direct sends unresolved (%d), disconnect required\n",
			ret);
}

void ua_mkii_lease_init(struct ua_device *ua)
{
	if (!mkii_direct)
		return;
	ua->lease.revision = 1;
	INIT_WORK(&ua->lease.work, ua_mkii_lease_work);
#if LINUX_VERSION_CODE >= KERNEL_VERSION(6, 13, 0)
	hrtimer_setup(&ua->lease.timer, ua_mkii_lease_expire, CLOCK_BOOTTIME, HRTIMER_MODE_ABS_SOFT);
#else
	hrtimer_init(&ua->lease.timer, CLOCK_BOOTTIME, HRTIMER_MODE_ABS_SOFT);
	ua->lease.timer.function = ua_mkii_lease_expire;
#endif
}

/* No device or worker locks at join. Exclude new arms first, then join
 * the independent timer and work while service and transport still run.
 */
void ua_mkii_lease_join(struct ua_device *ua, bool final)
{
	unsigned long flags;

	if (!mkii_direct)
		return;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	if (final)
		ua->lease.sealed = true;
	else
		ua->lease.detaching++;
	if (final || ua->lease.owner)
		ua->audio.mkii_mute_stopped = true;
	ua_mkii_lease_retire_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	hrtimer_cancel(&ua->lease.timer);
	flush_work(&ua->lease.work);
}

void ua_mkii_lease_detached(struct ua_device *ua)
{
	unsigned long flags;

	if (!mkii_direct)
		return;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	ua->lease.detaching--;
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
}

/* remove has its own ioctl barrier. Other terminal paths need to drain
 * CARD puts even if there was no active direct send.
 */
static void ua_mkii_lease_shutdown(struct ua_device *ua)
{
	if (!mkii_direct)
		return;
	ua_mkii_lease_join(ua, true);
	down_write(&ua->ioctl_sem);
	ua->removed = true;
	up_write(&ua->ioctl_sem);
}
