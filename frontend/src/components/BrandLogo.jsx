import React from 'react';

export default function BrandLogo({ compact = false }) {
  return (
    <div className="brand-logo" aria-label="SATYANK">
      <svg viewBox="0 0 48 48" role="img" aria-hidden="true">
        <defs>
          <linearGradient id="satyankMark" x1="8" y1="6" x2="40" y2="42" gradientUnits="userSpaceOnUse">
            <stop stopColor="#5B73E8" />
            <stop offset="1" stopColor="#243FA8" />
          </linearGradient>
        </defs>
        <rect x="2" y="2" width="44" height="44" rx="12" fill="url(#satyankMark)" />
        <path d="M24 8.5 35 12.5v8.1c0 7.4-4.2 13.4-11 16.9-6.8-3.5-11-9.5-11-16.9v-8.1l11-4Z" fill="#fff" fillOpacity=".96" />
        <path d="M18.2 23.1l3.7 3.7 7.9-8.2" fill="none" stroke="#2B50D8" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
        <circle cx="35" cy="11" r="7" fill="#14B8A6" stroke="#fff" strokeWidth="2" />
        <text x="35" y="14.1" textAnchor="middle" fontFamily="Arial, sans-serif" fontSize="7.5" fontWeight="800" fill="#fff">A+</text>
      </svg>
      {!compact && <div className="brand-logo-text"><strong>SATYANK</strong><span>Explainable grading</span></div>}
    </div>
  );
}
