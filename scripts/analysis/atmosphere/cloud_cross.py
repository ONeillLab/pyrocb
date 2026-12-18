# Sylvio Dos Reis, 2026
# Plots column cloud water, cloud ice and fire smoke maps by frame, with the simulated fire perimeter, surface wind and vertical wind at W_MAP_AGL.
# Also plots vertical cross sections between points A and B (asked for at run time) of QCLOUD, QICE, fire smoke and vertical wind,
# with the terrain coloured by Anderson fuel category, the fire line (φ=0) and the estimated radiative flux on the surface.
# Then combines each frame into a gif and an mp4
import sys
_, utils_path, profile, analysis_path = sys.argv

import os
import json
import sys
import datetime
import numpy as np
import geopandas as gpd
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.colors import BoundaryNorm
from matplotlib.collections import LineCollection
from matplotlib.patches import Patch
from scipy.spatial import cKDTree
from netCDF4 import Dataset
import imageio.v2 as imageio
from alpha_shapes.alpha_shapes import Alpha_Shaper
from wrf import getvar, to_np, CoordPair, vertcross, interpline, interplevel
sys.path.append(utils_path)
from geoutils import bound_expansion

print(profile)
analysis_dir = f"{analysis_path}{os.path.basename(profile)}"
print(analysis_dir)
gif_timestep = 1/12
gif_fps = 4

# --- Plot / grid config -------------------------------------------------------
SR = 7 # fire subgrid ratio (sr_x / sr_y from the namelist)
WIND_LEVEL = 0 # vertical level index for wind quiver (0 = surface)
QUIVER_SKIP = 12 # quiver arrow density
tag = 'Fire perimeter (φ=0)'
linecolor = 'red'
NBAC = False # unused in this script, no NBAC shapefile is wired in
SMOKE_VAR = 'fire_smoke'
QC_THRESH = 1e-6
QC_LEVELS = np.linspace(QC_THRESH, 5e-3, 15)
QI_THRESH = 1e-5
QI_LEVELS = np.linspace(QI_THRESH, 1e-3, 15)
SM_THRESH = 1e-6
SM_LEVELS = np.logspace(-6, -2, 15) # log spacing so the faint plume shows in the cross section
QC_COL_THRESH = 1e-3 # kg/m2, bounds for the density-weighted column amounts on the maps
QC_COL_LEVELS = np.logspace(-3, 0, 15)
QI_COL_THRESH = 1e-3 # kg/m2
QI_COL_LEVELS = np.logspace(-3, 0, 15)
SM_COL_THRESH = 1e-4 # check the fire_smoke units, then set the top from the printed max
SM_COL_LEVELS = np.logspace(-4, 0, 15)
CROSS_Z = np.arange(0, 8001, 200) # m MSL, fixed so every frame has the same vertical axis
W_LEVELS = np.linspace(-30, 30, 31) # m/s, symmetric about 0

# Discrete norms shared by the contours and the colour bars: one colour per level bin, so the bars show blocks instead of a gradient
QC_COL_NORM = BoundaryNorm(QC_COL_LEVELS, 256, extend='max')
SM_NORM = BoundaryNorm(SM_LEVELS, 256, extend='max')
QC_NORM = BoundaryNorm(QC_LEVELS, 256, extend='max')
QI_NORM = BoundaryNorm(QI_LEVELS, 256, extend='max')

W_MAP_AGL = 500 # m AGL for the vertical wind map on ax2
FRP_LEVELS = np.linspace(0, 50e3, 11) # kW/m2, 5 kW/m2 steps
FRP_NORM = BoundaryNorm(FRP_LEVELS, 256, extend='max')
N_FINE = 1500 # sample points along A-B for the fire grid quantities
FUEL_CSV = f"{profile}/profile/fuel_colours.csv" # Anderson fuel colours, one row per NFUEL_CAT

lat_a, lon_a = [float(v) for v in input("Point A (lat, lon): ").replace(',', ' ').split()]
lat_b, lon_b = [float(v) for v in input("Point B (lat, lon): ").replace(',', ' ').split()]
cross_start_pair = (lat_a, lon_a) # A (lat, lon)
cross_end_pair = (lat_b, lon_b) # B (lat, lon)

cross_start = CoordPair(lat=cross_start_pair[0], lon=cross_start_pair[1])
cross_end = CoordPair(lat=cross_end_pair[0], lon=cross_end_pair[1])

def load_wrfout(data_dir, date_str):
    path = f'{data_dir}wrfout_d03_{date_str}'
    return Dataset(path)


def to_utc_dt(row):
    date_val = row['ACQ_DATE']
    date_str = date_val.split(' ')[0] if isinstance(date_val, str) else pd.Timestamp(date_val).strftime('%Y-%m-%d')
    time_num = str(int(row['ACQ_TIME'])).zfill(4)
    dt = datetime.datetime.strptime(date_str + time_num, '%Y-%m-%d%H%M')
    return dt.replace(tzinfo=datetime.timezone.utc)


def filter_time(gdf, time, window=2.0):
    start_time = time - datetime.timedelta(hours=window / 2)
    end_time = time + datetime.timedelta(hours=window / 2)
    gdf2 = gdf[gdf.ACQ_DATETIME >= start_time]
    gdf2 = gdf2[gdf2.ACQ_DATETIME <= end_time]
    return gdf2, start_time, end_time

def relax_zone_remover(arr, sr):
    return arr[sr:-sr, sr:-sr]


def fire_perimeter_plot(ax, xf, yf, lfn, color='red', zorder=1, label='Fire perimeter (φ=0)'):
    if label is None:
        label = 'Fire perimeter (φ=0)'
    lfn_c = relax_zone_remover(lfn, SR)
    xf_c = relax_zone_remover(xf, SR)
    yf_c = relax_zone_remover(yf, SR)
    ax.contour(xf_c, yf_c, lfn_c, levels=[0], colors=color, linewidths=1.5, zorder=zorder)
    ax.plot([], [], color=color, label=label)

def read_var(ds, name, timeidx=0):
    return np.array(ds.variables[name][timeidx])


def destagger(arr, axis):
    lo = np.take(arr, np.arange(arr.shape[axis] - 1), axis=axis)
    hi = np.take(arr, np.arange(1, arr.shape[axis]), axis=axis)
    return (lo + hi) / 2.0


def earth_relative_wind(ds, level, timeidx=0):
    u_stag = read_var(ds, 'U', timeidx) # (bottom_top, south_north, west_east_stag)
    v_stag = read_var(ds, 'V', timeidx) # (bottom_top, south_north_stag, west_east)
    u = destagger(u_stag, axis=2)[level] # -> (south_north, west_east)
    v = destagger(v_stag, axis=1)[level]

    cosalpha = read_var(ds, 'COSALPHA', timeidx)
    sinalpha = read_var(ds, 'SINALPHA', timeidx)
    u_earth = u * cosalpha - v * sinalpha
    v_earth = u * sinalpha + v * cosalpha
    return u_earth, v_earth


def wind_plot(ax, data, xcoords, ycoords, level, quiver_skip, color='white'):
    u2d, v2d = earth_relative_wind(data, level)
    qv = ax.quiver(
        xcoords[::quiver_skip, ::quiver_skip], ycoords[::quiver_skip, ::quiver_skip],
        u2d[::quiver_skip, ::quiver_skip], v2d[::quiver_skip, ::quiver_skip],
        color=color, scale=300, scale_units='width',
        pivot='tail', width=0.002
    )
    return qv


def alpha_shape_from_points(points_gdf, min_points=4):
    if len(points_gdf) < min_points:
        return None
    points = np.array([(geom.x, geom.y) for geom in points_gdf.geometry])
    try:
        shaper = Alpha_Shaper(points)
        alpha_opt, alpha_shape = shaper.optimize()
    except Exception as e:
        print(f"Alpha shape fit failed ({len(points_gdf)} points): {e}")
        return None
    return gpd.GeoSeries([alpha_shape], crs=points_gdf.crs)


# --- Load config --------------------------------------
bounds = ()
with open(f"{profile}/profile/config.json", 'r') as f:
    data = json.load(f)
    bounds = tuple(data["bounds"])
with open(f"{profile}/profile/profile", 'r') as p:
    name = p.read().strip()
north, east, south, west = bound_expansion((bounds[0][1], bounds[0][0]), (bounds[1][1], bounds[1][0]))
print(f"North: {north}, East: {east}, South: {south}, West: {west}")
print(name)

# --- Anderson fuel colours from the profile folder ----------------------------
fuel_df = pd.read_csv(FUEL_CSV)
fuel_colors = dict(zip(fuel_df["NFUEL_CAT"].astype(int), fuel_df["color"]))
if "label" in fuel_df.columns:
    fuel_labels = dict(zip(fuel_df["NFUEL_CAT"].astype(int), fuel_df["label"]))
else:
    fuel_labels = {cat: f"Fuel {cat}" for cat in fuel_colors}

wrfouts = {}

cloud_output_path = f"{analysis_dir}/atmosphere/cloud_cross"
os.makedirs(cloud_output_path, exist_ok=True)

# --- Index available wrfout files by time -------------------------------------
format_string = '%Y-%m-%d_%H:%M:%S'
for out_file in os.scandir(f"{profile}"):
    if not out_file.is_file():
        continue
    if not out_file.name.startswith("wrfout_d03"):
        continue
    time_str = out_file.name[len("wrfout_d03_"):]
    out_time = datetime.datetime.strptime(time_str, format_string).replace(tzinfo=datetime.timezone.utc)
    wrfouts[out_file.path] = out_time
start_time = min(wrfouts.values())
end_time = max(wrfouts.values())

# Open the earliest wrfout once for the static fields: TIGN_G (ignition time, not plotted in this script)
# and the fire grid coordinates and fuel category used along the A-B cross section.
earliest_file = min(wrfouts, key=wrfouts.get)
with Dataset(earliest_file) as ds0:
    ignition = read_var(ds0, 'TIGN_G')
    fx0 = relax_zone_remover(read_var(ds0, 'FXLONG'), SR)
    fy0 = relax_zone_remover(read_var(ds0, 'FXLAT'), SR)
    nfuel = relax_zone_remover(read_var(ds0, 'NFUEL_CAT'), SR).astype(int) # fire grid, assumed static
ignition = relax_zone_remover(ignition, SR)
ignition_masked = np.ma.masked_where(ignition >= 1e6, ignition)

# Points along A-B on the fire grid, looked up once since the fire grid doesn't move
s_fine = np.linspace(0, 1, N_FINE)
lat_fine = lat_a + s_fine * (lat_b - lat_a)
lon_fine = lon_a + s_fine * (lon_b - lon_a)
cos0 = np.cos(np.radians((lat_a + lat_b) / 2)) # scale lon so the nearest-point search is roughly isotropic
tree = cKDTree(np.column_stack([fx0.ravel() * cos0, fy0.ravel()]))
_, fire_idx = tree.query(np.column_stack([lon_fine * cos0, lat_fine]))
fuel_line = nfuel.ravel()[fire_idx]
fuel_breaks = np.flatnonzero(np.diff(fuel_line) != 0) + 1 # where the fuel category changes along A-B
fuel_starts = np.r_[0, fuel_breaks]
fuel_ends = np.r_[fuel_breaks, len(fuel_line)]

# --- Main loop: one frame per gif_timestep ------------------------------------
current_time = start_time
i = 0
saved_files = [] # track filenames in order for the GIF and mp4
while current_time <= end_time:
    closest_wrfout = None
    for wname, wtime in wrfouts.items():
        if wtime <= current_time and (closest_wrfout is None or closest_wrfout[1] < wtime):
            closest_wrfout = (wname, wtime)

    if closest_wrfout is None:
        current_time += datetime.timedelta(hours=gif_timestep)
        continue

    print(f"Frame: {current_time}, wrfout: {closest_wrfout[1]}")

    with Dataset(closest_wrfout[0]) as ds:
        # Atmospheric grid coords (degrees lat/lon for real data — NOT km)
        xlon = read_var(ds, 'XLONG') # (south_north, west_east)
        xlat = read_var(ds, 'XLAT')

        # Fire subgrid coords
        xf = read_var(ds, 'FXLONG') # (south_north_subgrid, west_east_subgrid)
        yf = read_var(ds, 'FXLAT')

        # Fire and terrain fields
        lfn = read_var(ds, 'LFN') # level-set function
        hgt = read_var(ds, 'HGT') # terrain height (atm grid)

        # 3D fields (kept 3D for the cross sections)
        z = getvar(ds, "z") # height MSL (m)
        qcloud3d = getvar(ds, "QCLOUD")
        qice3d = getvar(ds, "QICE")
        w3d = getvar(ds, "wa") # destaggered vertical wind (m/s)
        if "fire_smoke" in ds.variables:
            smoke3d = getvar(ds, "fire_smoke")
        elif "tr17_1" in ds.variables:
            smoke3d = getvar(ds, "tr17_1")
        else:
            smoke3d = qcloud3d * 0

        qcloud_cross = to_np(vertcross(qcloud3d, z, levels=CROSS_Z, wrfin=ds, start_point=cross_start, end_point=cross_end))
        qice_cross = to_np(vertcross(qice3d, z, levels=CROSS_Z, wrfin=ds, start_point=cross_start, end_point=cross_end))
        smoke_cross = to_np(vertcross(smoke3d, z, levels=CROSS_Z, wrfin=ds, start_point=cross_start, end_point=cross_end))
        w_cross = to_np(vertcross(w3d, z, levels=CROSS_Z, wrfin=ds, start_point=cross_start, end_point=cross_end))

        n_cross = qcloud_cross.shape[-1]
        lat_line = np.linspace(cross_start_pair[0], cross_end_pair[0], n_cross)
        terrain_line = to_np(interpline(getvar(ds, "HGT"), wrfin=ds, start_point=cross_start, end_point=cross_end))

        # Fire grid quantities along A-B (same points as fuel_line)
        terrain_fine = np.interp(s_fine, np.linspace(0, 1, n_cross), terrain_line)
        lfn_line = relax_zone_remover(lfn, SR).ravel()[fire_idx]
        if "FGRNHFX" in ds.variables:
            frp_line = relax_zone_remover(read_var(ds, "FGRNHFX"), SR).ravel()[fire_idx]
        else:
            frp_line = lfn_line * 0
        fire_cross_idx = np.flatnonzero(np.diff(np.sign(lfn_line)) != 0) # where phi=0 crosses A-B

        # Vertical wind on a constant height AGL surface for the map
        w_map = np.ma.masked_invalid(to_np(interplevel(w3d, getvar(ds, "height_agl"), W_MAP_AGL)))

        rho = to_np(getvar(ds, "pressure")) * 100 / (287.04 * to_np(getvar(ds, "tk"))) # air density (kg/m3)
        dz = np.diff((read_var(ds, 'PH') + read_var(ds, 'PHB')) / 9.81, axis=0) # layer thickness (m)
        qcloud = (to_np(qcloud3d) * rho * dz).sum(axis=0) # column amount (kg/m2)
        qice = (to_np(qice3d) * rho * dz).sum(axis=0) # column amount (kg/m2)
        smoke = (to_np(smoke3d) * rho * dz).sum(axis=0)

        print(f"max qcloud: {qcloud.max():.2e}  qice: {qice.max():.2e}  smoke: {smoke.max():.2e}")
        w_np = to_np(w3d)
        w_idx = np.unravel_index(np.nanargmax(w_np), w_np.shape) # (bottom_top, south_north, west_east)
        print(f"max w: {w_np[w_idx]:.2f} m/s at lat {xlat[w_idx[1], w_idx[2]]:.4f}, lon {xlon[w_idx[1], w_idx[2]]:.4f}, z {to_np(z)[w_idx]:.0f} m MSL")
        print(f"max qcloud_cross: {np.nanmax(qcloud_cross):.2e}  qice_cross: {np.nanmax(qice_cross):.2e}  smoke_cross: {np.nanmax(smoke_cross):.2e} w_cross {np.nanmax(w_cross):.2e}")

        qcloud_m = np.ma.masked_where(qcloud < QC_COL_THRESH, qcloud)
        qice_m = np.ma.masked_where(qice   < QI_COL_THRESH, qice)
        smoke_m = np.ma.masked_where(smoke  < SM_COL_THRESH, smoke)

        # Cross section masks (each uses its own values, NaNs = below terrain)
        qcloud_cross_m = np.ma.masked_where(~np.isfinite(qcloud_cross) | (qcloud_cross < QC_THRESH), qcloud_cross)
        qice_cross_m = np.ma.masked_where(~np.isfinite(qice_cross) | (qice_cross < QI_THRESH), qice_cross)
        smoke_cross_m = np.ma.masked_where(~np.isfinite(smoke_cross) | (smoke_cross < SM_THRESH), smoke_cross)
        w_cross_m = np.ma.masked_invalid(w_cross)

        fig, axes = plt.subplots(2, 2, figsize=(24, 20))
        fig.subplots_adjust(left=0.04, right=0.93, bottom=0.14, top=0.95, wspace=0.8, hspace=0.25) # fixed layout, colour bars sit in their own inset axes so they never resize the panels
        (ax1, ax2), (ax3, ax4) = axes
        for ax in axes.ravel():
            ax.set_box_aspect(1) # every panel is drawn as a square box

        # ── TOP LEFT: terrain + fire perimeter + wind + qcloud + qice + cross section line ──
        CS = ax1.contourf(xlon, xlat, hgt, levels=20, cmap='gray')
        cbar1 = fig.colorbar(CS, cax=ax1.inset_axes([1.03, 0, 0.03, 1]))
        cbar1.set_label('Terrain height (m)')

        qv = wind_plot(ax1, ds, xlon, xlat, WIND_LEVEL, QUIVER_SKIP, color='white')
        qv.set_zorder(3) # draw the arrows on top of the QCLOUD fill
        plt.quiverkey(qv, 0.85, 1.03, U=10, label='10 m/s', labelpos='E', coordinates='axes', color='k')

        fire_perimeter_plot(ax1, xf, yf, lfn, color=linecolor, label=tag, zorder= 4)

        CSq = ax1.contourf(xlon, xlat, qcloud_m, levels=QC_COL_LEVELS, norm=QC_COL_NORM, cmap='Blues', alpha=0.6, extend='max', zorder=2)
        cbarq = fig.colorbar(plt.cm.ScalarMappable(norm=QC_COL_NORM, cmap='Blues'), cax=ax1.inset_axes([1.23, 0, 0.03, 1]), extend='max', alpha=0.6, ticks=QC_COL_LEVELS, format='%.1e') # discrete colour bar
        cbarq.set_label('QCLOUD column (kg/m²)')

        ax1.contour(xlon, xlat, qice_m, levels=QI_COL_LEVELS, colors='plum', linewidths=0.8, zorder=3)
        ax1.plot([], [], color='plum', label='QICE (column)')

        ax1.plot([cross_start_pair[1], cross_end_pair[1]], [cross_start_pair[0], cross_end_pair[0]], 'r--', linewidth=1.5, zorder=6, label='Cross section')
        ax1.text(cross_start_pair[1], cross_start_pair[0], ' A', fontsize=14, fontweight='bold', color='w', zorder=7)
        ax1.text(cross_end_pair[1], cross_end_pair[0], ' B', fontsize=14, fontweight='bold', color='w', zorder=7)

        ax1.set_title('Terrain + fire perimeter + wind + QCLOUD + QICE')
        ax1.set_xlabel('Longitude (°)')
        ax1.set_ylabel('Latitude (°)')
        ax1.legend(loc='upper left', fontsize=8)

        # ── TOP RIGHT: vertical wind + qcloud + qice + fire smoke ──
        xf_c = relax_zone_remover(xf, SR)
        yf_c = relax_zone_remover(yf, SR)

        CSw2 = ax2.contourf(xlon, xlat, w_map, levels=W_LEVELS, cmap='PRGn', extend='both', zorder=1)
        fig.colorbar(CSw2, cax=ax2.inset_axes([1.03, 0, 0.03, 1])).set_label(f'Vertical wind at {W_MAP_AGL} m AGL (m/s)')

        if qcloud_m.count() > 0:
            ax2.contour(xlon, xlat, qcloud_m, levels=QC_COL_LEVELS, colors='cornflowerblue', linewidths=0.8, zorder=3)
            ax2.plot([], [], color='cornflowerblue', label='QCLOUD (column)')

        if qice_m.count() > 0:
            ax2.contour(xlon, xlat, qice_m, levels=QI_COL_LEVELS, colors='plum', linewidths=0.8, zorder=3)
            ax2.plot([], [], color='plum', label='QICE (column)')

        if smoke_m.count() > 0:
            ax2.contour(xlon, xlat, smoke_m, levels=SM_COL_LEVELS, colors='k', linewidths=0.6, alpha=0.7, zorder=4)
            ax2.plot([], [], color='k', label='fire_smoke (column)')

        fire_perimeter_plot(ax2, xf, yf, lfn, color=linecolor, label=tag, zorder=5)

        ax2.plot([cross_start_pair[1], cross_end_pair[1]], [cross_start_pair[0], cross_end_pair[0]], 'k--', linewidth=1.2, zorder=6, label='Cross section')

        ax2.set_title('Vertical wind + QCLOUD + QICE + fire smoke')
        ax2.set_xlabel('Longitude (°)')
        ax2.set_ylabel('Latitude (°)')
        ax2.legend(loc='upper left', fontsize=8)
        # ── BOTTOM LEFT: cross section qcloud + qice + fire smoke (all filled) ──
        if smoke_cross_m.count() > 0:
            ax3.contourf(lat_line, CROSS_Z, smoke_cross_m, levels=SM_LEVELS, norm=SM_NORM, cmap='gray_r', alpha=0.6, extend='max', zorder=2)
        fig.colorbar(plt.cm.ScalarMappable(norm=SM_NORM, cmap='gray_r'), cax=ax3.inset_axes([1.03, 0, 0.03, 1]), extend='max', alpha=0.6, ticks=SM_LEVELS, format='%.1e').set_label('fire_smoke') # always drawn so the layout is the same every frame

        if qcloud_cross_m.count() > 0:
            ax3.contourf(lat_line, CROSS_Z, qcloud_cross_m, levels=QC_LEVELS, cmap='Blues', norm=QC_NORM, alpha=0.6, extend='max', zorder=3)
            ax3.plot([], [], color='cornflowerblue', label='QCLOUD')
        fig.colorbar(plt.cm.ScalarMappable(norm=QC_NORM, cmap='Blues'), cax=ax3.inset_axes([1.23, 0, 0.03, 1]), extend='max', alpha=0.6, ticks=QC_LEVELS, format='%.1e').set_label('QCLOUD (kg/kg)')

        if qice_cross_m.count() > 0:
            ax3.contourf(lat_line, CROSS_Z, qice_cross_m, levels=QI_LEVELS, cmap='Purples', norm=QI_NORM, alpha=0.6, extend='max', zorder=3)
            ax3.plot([], [], color='plum', label='QICE')
        fig.colorbar(plt.cm.ScalarMappable(norm=QI_NORM, cmap='Purples'), cax=ax3.inset_axes([1.43, 0, 0.03, 1]), extend='max', alpha=0.6, ticks=QI_LEVELS, format='%.1e').set_label('QICE (kg/kg)')

        ax3.set_ylim(CROSS_Z[0], CROSS_Z[-1])
        ax3.set_title('Cross section: QCLOUD + QICE + fire smoke')
        ax3.set_xlabel('Latitude (°)')
        ax3.set_ylabel('Height MSL (m)')
        # ── BOTTOM RIGHT: cross section qcloud + qice + vertical wind ──
        CSw = ax4.contourf(lat_line, CROSS_Z, w_cross_m, levels=W_LEVELS, cmap='PRGn', extend='both', zorder=2)
        fig.colorbar(CSw, cax=ax4.inset_axes([1.03, 0, 0.03, 1])).set_label('Vertical wind (m/s)')

        if qcloud_cross_m.count() > 0:
            ax4.contour(lat_line, CROSS_Z, qcloud_cross_m, levels=QC_LEVELS, colors='cornflowerblue', linewidths=0.8, zorder=3)
            ax4.plot([], [], color='cornflowerblue', label='QCLOUD')

        if qice_cross_m.count() > 0:
            ax4.contour(lat_line, CROSS_Z, qice_cross_m, levels=QI_LEVELS, colors='plum', linewidths=0.8, zorder=3)
            ax4.plot([], [], color='plum', label='QICE')

        ax4.set_ylim(CROSS_Z[0], CROSS_Z[-1])
        ax4.set_title('Cross section: QCLOUD + QICE + vertical wind')
        ax4.set_xlabel('Latitude (°)')
        ax4.set_ylabel('Height MSL (m)')

        # ── BOTH CROSS SECTIONS: fuel-coloured terrain + fire line + FRP on the surface ──
        frp_pts = np.column_stack([lat_fine, terrain_fine])
        frp_segs = np.stack([frp_pts[:-1], frp_pts[1:]], axis=1)
        frp_on = frp_line[:-1] > 0.01
        for ax in (ax3, ax4):
            # terrain filled with the Anderson fuel colour, one fill per run of the same category
            for fs, fe in zip(fuel_starts, fuel_ends):
                sl = slice(fs, min(fe + 1, len(lat_fine)))
                ax.fill_between(lat_fine[sl], CROSS_Z[0], terrain_fine[sl], color=fuel_colors.get(int(fuel_line[fs]), '#000000'), lw=0, zorder=4)
            ax.plot(lat_fine, terrain_fine, color='k', lw=0.6, zorder=4.5)

            # fire line where phi=0 crosses the transect
            for k, j in enumerate(fire_cross_idx):
                ax.axvline(lat_fine[j], color='red', ls='--', lw=1.2, zorder=6, label='Fire line (φ=0)' if k == 0 else None)
                ax.plot(lat_fine[j], terrain_fine[j], 'v', color='red', ms=8, zorder=7)

            # thick radiative flux line on the terrain, only where there is fire
            if frp_on.any():
                lc = LineCollection(frp_segs[frp_on], cmap='inferno', norm=FRP_NORM, linewidths=6, capstyle='butt', zorder=5)
                lc.set_array(frp_line[:-1][frp_on])
                ax.add_collection(lc)
            fig.colorbar(plt.cm.ScalarMappable(norm=FRP_NORM, cmap='copper_r'), cax=ax.inset_axes([0.1, -0.22, 0.8, 0.03]), orientation='horizontal', extend='max', ticks=FRP_LEVELS).set_label(f'Ground fire heat flux (W/m²)')

            ax.set_ylim(CROSS_Z[0], CROSS_Z[-1])
            handles, labels = ax.get_legend_handles_labels()
            handles += [Patch(color=fuel_colors[c], label=fuel_labels.get(c, f"Fuel {c}")) for c in np.unique(fuel_line) if c in fuel_colors]
            ax.legend(handles=handles, loc='upper left', fontsize=7, ncol=2)

        fig.suptitle(current_time.strftime(format_string))
        frame_name = current_time.strftime("%Y%m%d-%H%M")
        frame_path = f"{cloud_output_path}/cloud_cross_{frame_name}.png"
        plt.savefig(frame_path, dpi=150) # no bbox_inches='tight' so every frame is exactly the same size
        plt.close(fig)
        saved_files.append(frame_path)

    i += 1
    current_time += datetime.timedelta(hours=gif_timestep)

print(f"Saved {i} frames to {cloud_output_path}")

# --- Assemble the frames into a GIF and an mp4 -------------------------------------------
if len(saved_files) > 1:
    gif_path = f"{cloud_output_path}/cloud_cross_animation.gif"
    with imageio.get_writer(gif_path, mode='I', fps=gif_fps, loop=0) as writer:
        for fname in saved_files:
            writer.append_data(imageio.imread(fname))
    print(f'Saved animation: {gif_path}')

    video_path = f"{cloud_output_path}/cloud_cross_animation.mp4"
    with imageio.get_writer(video_path, fps=gif_fps, codec='libx264', quality=8, pixelformat='yuv420p') as writer:
        for fname in saved_files:
            writer.append_data(imageio.imread(fname))
    print(f'Saved video: {video_path}')
else:
    print('No frames were saved — skipping GIF and video creation.')