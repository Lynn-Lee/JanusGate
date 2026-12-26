export function onboardingStatus(dismissed: boolean, complete = false) {
  const flags = { has_asset: true, has_account: complete, has_permission_or_acl: complete, has_session: complete };
  const steps = Object.entries(flags).map(([key, completed]) => ({ key, completed }));
  return { ...flags, steps, completed_count: steps.filter(step => step.completed).length, total_steps: steps.length, dismissed };
}
