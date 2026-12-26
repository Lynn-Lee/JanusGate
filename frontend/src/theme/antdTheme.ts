import { theme as antdTheme, type ThemeConfig } from 'antd';
import { FONT_FAMILY_MONO, FONT_FAMILY_SANS, RADIUS, FONT_SCALE, SPACING_SCALE, getThemeTokens, type ThemeMode, type DensityMode } from './tokens';

export function buildAntdTheme(mode: ThemeMode, density: DensityMode = 'default'): ThemeConfig {
  const t = getThemeTokens(mode);
  const algorithms = [mode === 'dark' ? antdTheme.darkAlgorithm : antdTheme.defaultAlgorithm];
  if (density === 'compact') {
    algorithms.push(antdTheme.compactAlgorithm);
  }

  return {
    algorithm: algorithms,
    cssVar: { prefix: 'ant' },
    token: {
      fontFamily: FONT_FAMILY_SANS,
      fontFamilyCode: FONT_FAMILY_MONO,
      fontSize: 14,
      controlHeight: density === 'compact' ? 28 : 32,
      controlHeightLG: 40,
      colorPrimary: t.brand.primary,
      colorPrimaryHover: t.brand.hover,
      colorPrimaryActive: t.brand.active,
      colorLink: t.brand.text,
      colorLinkHover: mode === 'dark' ? t.text.primary : t.brand.hover,
      colorLinkActive: mode === 'dark' ? t.brand.text : t.brand.active,
      colorSuccess: t.semantic.success.dot,
      colorWarning: t.semantic.warning.dot,
      colorError: t.semantic.danger.dot,
      colorInfo: t.semantic.info.dot,
      colorBgLayout: t.bg.canvas,
      colorBgContainer: t.bg.surface,
      colorBgElevated: t.bg.elevated,
      colorFillAlter: t.bg.subtle,
      colorFillSecondary: t.bg.hover,
      colorBorder: t.border.control,
      colorBorderSecondary: t.border.subtle,
      colorText: t.text.primary,
      colorTextSecondary: t.text.secondary,
      colorTextTertiary: t.text.tertiary,
      colorTextPlaceholder: t.text.tertiary,
      colorTextDisabled: t.text.disabled,
      borderRadius: RADIUS.sm,
      borderRadiusSM: RADIUS.xs,
      borderRadiusLG: RADIUS.md,
      boxShadow: t.shadow.sm,
      boxShadowSecondary: t.shadow.md,
      controlOutline: t.focus.ring,
      controlOutlineWidth: 2
    },
    components: {
      Breadcrumb: {
        itemColor: t.text.secondary,
        linkColor: t.text.secondary,
        separatorColor: t.text.secondary,
        lastItemColor: t.text.primary
      },
      Dropdown: { colorError: t.semantic.danger.fg },
      Layout: {
        bodyBg: t.bg.canvas,
        headerBg: t.bg.surface,
        headerHeight: 56,
        headerPadding: '0 20px',
        siderBg: t.bg.surface,
        triggerBg: t.bg.surface,
        triggerColor: t.text.secondary
      },
      Menu: {
        itemBg: 'transparent',
        subMenuItemBg: 'transparent',
        itemColor: t.text.secondary,
        itemHoverColor: t.text.primary,
        itemHoverBg: t.bg.subtle,
        itemSelectedColor: t.brand.text,
        itemSelectedBg: t.brand.softBg,
        groupTitleColor: t.text.tertiary,
        groupTitleFontSize: 12,
        itemBorderRadius: RADIUS.sm,
        itemHeight: 36,
        itemMarginInline: 8,
        itemMarginBlock: 2,
        iconSize: 15
      },
      Form: { itemMarginBottom: 16 },
      Radio: {
        colorPrimary: t.brand.text,
        colorPrimaryHover: t.brand.text,
        colorPrimaryActive: t.brand.text
      },
      Table: {
        cellPaddingBlockSM: density === 'compact' ? 6 : 10,
        cellPaddingInlineSM: density === 'compact' ? 10 : 12,
        headerBg: t.bg.subtle,
        headerColor: t.text.secondary,
        headerSplitColor: t.border.subtle,
        borderColor: t.border.subtle,
        rowHoverBg: t.bg.subtle,
        cellPaddingBlock: density === 'compact' ? 6 : 10,
        cellPaddingInline: density === 'compact' ? 10 : 12,
        headerBorderRadius: RADIUS.md
      },
      Button: {
        colorError: t.semantic.danger.solidBg,
        colorErrorHover: t.semantic.danger.solidBgHover,
        colorErrorActive: t.semantic.danger.solidBgActive,
        colorPrimaryHover: mode === 'dark' ? t.brand.active : t.brand.hover,
        borderRadius: RADIUS.sm,
        controlHeight: density === 'compact' ? 28 : 32,
        controlHeightLG: 40,
        defaultBg: t.bg.surface,
        defaultBorderColor: t.border.strong,
        defaultColor: t.text.primary,
        defaultHoverColor: t.brand.text,
        defaultActiveColor: t.brand.text,
        primaryShadow: 'none',
        dangerShadow: 'none',
        defaultShadow: 'none'
      },
      Input: {
        borderRadius: RADIUS.sm,
        activeBg: t.bg.surface,
        hoverBg: t.bg.surface,
        activeBorderColor: t.brand.text,
        hoverBorderColor: t.border.strong,
        activeShadow: `0 0 0 2px ${t.focus.ring}`
      },
      Select: {
        borderRadius: RADIUS.sm,
        optionSelectedBg: t.brand.softBg,
        optionSelectedColor: t.brand.text,
        optionActiveBg: t.bg.subtle
      },
      Tag: {
        borderRadiusSM: RADIUS.xs,
        defaultBg: t.semantic.neutral.bg,
        defaultColor: t.semantic.neutral.fg
      },
      Card: {
        borderRadiusLG: RADIUS.md,
        headerBg: 'transparent',
        headerFontSize: FONT_SCALE.lg.size,
        headerHeight: 48,
        bodyPadding: density === 'compact' ? SPACING_SCALE[3] : SPACING_SCALE[4]
      },
      Modal: {
        borderRadiusLG: RADIUS.lg,
        contentBg: t.bg.elevated,
        headerBg: t.bg.elevated,
        titleFontSize: 16
      },
      Drawer: {
        colorBgElevated: t.bg.elevated
      },
      Tabs: {
        itemColor: t.text.secondary,
        itemHoverColor: t.text.primary,
        itemSelectedColor: t.brand.text,
        inkBarColor: t.brand.text,
        horizontalMargin: '0 0 16px 0'
      }
    }
  };
}

export const cinemaTheme = buildAntdTheme('dark');
