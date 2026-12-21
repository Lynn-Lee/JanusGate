export interface BrandLogoProps {
  variant?: 'mark' | 'lockup';
  size?: 20 | 24 | 28 | 32 | 36;
  badge?: string;
}

export function BrandLogo({ variant = 'lockup', size = 28, badge }: BrandLogoProps) {
  return (
    <span className="jg-brand">
      <svg
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 32 32"
        width={size}
        height={size}
        fill="none"
        role="img"
        aria-label="JanusGate"
      >
        {/* 外层精密安全框（8px 圆角，贴合企业级几何比例） */}
        <rect
          x="2"
          y="2"
          width="28"
          height="28"
          rx="7"
          fill="var(--jg-brand-primary, #1D4ED8)"
        />
        {/* 内层建筑门拱（左侧入站柱 + 右侧出站柱，顶部双弧交汇） */}
        <path
          d="M9.5 23.5V14.5C9.5 10.9101 12.4101 8 16 8C19.5899 8 22.5 10.9101 22.5 14.5V23.5"
          stroke="#FFFFFF"
          strokeWidth="2.4"
          strokeLinecap="round"
        />
        {/* 双向门槛基线（强化“门”的建筑锚定感） */}
        <path
          d="M7.5 23.5H12.5M19.5 23.5H24.5"
          stroke="#FFFFFF"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeOpacity="0.88"
        />
        {/* 中心零信任锁芯节点（圆环 + 垂直锁舌） */}
        <circle cx="16" cy="14.5" r="2.25" fill="#FFFFFF" />
        <path
          d="M16 16.5V21"
          stroke="#FFFFFF"
          strokeWidth="2.2"
          strokeLinecap="round"
        />
      </svg>
      {variant === 'lockup' && <span aria-hidden>Janus<span>Gate</span></span>}
      {badge && <small>{badge}</small>}
    </span>
  );
}
