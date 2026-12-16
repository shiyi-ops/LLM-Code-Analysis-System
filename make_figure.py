from matplotlib import font_manager
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch

font_manager.fontManager.addfont(r"C:\Windows\Fonts\msyh.ttc")
plt.rcParams["font.family"] = "Microsoft YaHei"
plt.rcParams["axes.unicode_minus"] = False

W, H = 6.9, 4.3
fig, ax = plt.subplots(figsize=(W, H), dpi=300)
ax.set_xlim(0, W)
ax.set_ylim(0, H)
ax.axis("off")

EDGE = "#4A4A4A"
ARROW = "#4D4D4D"

COLORS = {
    "analysis": ("#DCE9F5", "#3D6D99"),
    "agent": ("#E3F0E6", "#4B7A57"),
    "check": ("#FBE8D8", "#B26B36"),
    "tiera": ("#DDEFD9", "#4F7C45"),
    "tierb": ("#EFEFEF", "#7A7A7A"),
    "out": ("#E8E3F2", "#6A5A8C"),
}


def add_box(x, y, w, h, text, kind, fontsize=7.7, weight="normal"):
    fc, ec = COLORS[kind]
    patch = FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.015,rounding_size=0.09",
        linewidth=0.95, edgecolor=ec, facecolor=fc, zorder=3,
    )
    ax.add_patch(patch)
    ax.text(
        x + w / 2, y + h / 2, text,
        ha="center", va="center", fontsize=fontsize,
        color="#222222", fontweight=weight, linespacing=1.28, zorder=4,
    )


def arrow(x1, y1, x2, y2, rad=0.0, style="-|>", ls="-", lw=0.85, color=ARROW, z=2):
    ax.annotate(
        "", xy=(x2, y2), xytext=(x1, y1),
        arrowprops=dict(
            arrowstyle=style, color=color, lw=lw, linestyle=ls,
            shrinkA=1.2, shrinkB=1.2,
            connectionstyle=f"arc3,rad={rad}",
        ),
        zorder=z,
    )


# Top row — evidence-grounded Tier A path
TOP_Y, TOP_H = 3.33, 0.72
add_box(0.18, TOP_Y, 1.05, TOP_H, "源码 /\n目录", "analysis")
add_box(1.42, TOP_Y, 1.28, TOP_H, "Semgrep 扫描\n证据归一化", "analysis")
add_box(2.88, TOP_Y, 1.28, TOP_H, "证据约束生成\nPrompt + Schema", "agent")
add_box(4.34, TOP_Y, 1.05, TOP_H, "C1–C4\n程序化校验", "check")
add_box(5.58, TOP_Y, 1.12, TOP_H, "Tier A\n精确报告", "tiera")

for x1, x2 in [(1.23, 1.42), (2.70, 2.88), (4.16, 4.34), (5.39, 5.58)]:
    arrow(x1, TOP_Y + TOP_H / 2, x2, TOP_Y + TOP_H / 2)

ax.text(5.45, TOP_Y + TOP_H + 0.14, "通过", ha="center", va="bottom",
        fontsize=6.6, color="#4F7C45")

# Semantic retry loop
RETRY_Y, RETRY_H = 2.03, 0.80
add_box(3.30, RETRY_Y, 1.58, RETRY_H,
        "语义重试 1 次\n附带错误反馈\n仍失败则剔除", "check", fontsize=7.1)
arrow(4.83, TOP_Y, 4.62, RETRY_Y + RETRY_H, rad=-0.18)
ax.text(4.93, 2.86, "有违例", ha="left", va="center", fontsize=6.5, color="#8A4B22")
arrow(3.72, RETRY_Y + RETRY_H, 3.54, TOP_Y, rad=0.20)
ax.text(2.82, 2.96, "带反馈重问", ha="left", va="center", fontsize=6.3, color="#555555")

# Tier B lane — independent second pass
B_Y, B_H = 0.98, 0.68
add_box(1.42, B_Y, 1.58, B_H, "Tier B 独立审查\n无证据、无行号", "tierb", fontsize=7.3)
add_box(3.30, B_Y, 1.58, B_H, "Tier B 补充观察\n仅文件 / CWE 级", "tierb", fontsize=7.3)
add_box(5.18, 0.88, 1.50, 0.90, "前端分层展示\n八指标与 CSV", "out", fontsize=7.3)

# Source to Tier B: dashed vertical channel
ax.plot([0.705, 0.705], [TOP_Y, B_Y + B_H / 2], color=ARROW,
        lw=0.85, ls=(0, (3, 2.2)), zorder=2)
arrow(0.705, B_Y + B_H / 2, 1.42, B_Y + B_H / 2)
ax.text(0.80, 2.18, "源码全文", rotation=90, ha="left", va="center",
        fontsize=6.2, color="#666666")

arrow(3.00, B_Y + B_H / 2, 3.30, B_Y + B_H / 2)
arrow(4.88, B_Y + B_H / 2, 5.18, 1.30)
# Tier A to display
arrow(6.14, TOP_Y, 6.14, 1.78)
ax.text(6.20, 2.25, "A 级", rotation=90, ha="left", va="center",
        fontsize=6.2, color="#4F7C45")

# Small lane labels
ax.text(0.18, 0.63, "B 级：独立补充（不定位、不计入 A 级指标）",
        ha="left", va="center", fontsize=6.3, color="#666666")

fig.savefig("fig1_flow.png", dpi=300, bbox_inches="tight", facecolor="white")
print("saved fig1_flow.png")
