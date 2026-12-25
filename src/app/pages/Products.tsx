import { fetchApi, listItems } from "../../lib/api";
import { useState, useEffect } from "react";
import { Search, Plus, Edit2, Trash2, Package, X, Hash, DollarSign } from "lucide-react";
import { motion, AnimatePresence } from "motion/react";
import { toast } from "sonner";

type Product = {
  id: string;
  code?: string;
  name: string;
  description?: string;
  hsn: string;
  price: number;
  category?: string;
  gstRate?: number | null;
  unit?: string | null;
};

export function Products() {
  const [products, setProducts] = useState<Product[]>([]);
  const [searchTerm, setSearchTerm] = useState("");
  const [selectedProduct, setSelectedProduct] = useState<Product | null>(null);
  const [isEditing, setIsEditing] = useState(false);
  const [isCreating, setIsCreating] = useState(false);
  const [formData, setFormData] = useState<Partial<Product>>({});

  const load = async () => {
    const records = await fetchApi("/products");
    setProducts(listItems(records).map((r: any) => ({ ...r, gstRate: r.gst_rate })));
  };
  useEffect(() => { load().catch(e => toast.error(e.message)); }, []);

  const handleClosePanel = () => {
    setSelectedProduct(null);
    setIsEditing(false);
    setIsCreating(false);
    setFormData({});
  };

  const handleView = (p: Product) => {
    setSelectedProduct(p);
    setFormData(p);
    setIsEditing(false);
    setIsCreating(false);
  };

  const handleEdit = (p: Product) => {
    setSelectedProduct(p);
    setFormData(p);
    setIsEditing(true);
    setIsCreating(false);
  };

  const handleCreate = () => {
    setSelectedProduct(null);
    const defaults = JSON.parse(localStorage.getItem("shopmanager_settings") || "{}").productDefaults || {};
    setFormData({ unit: defaults.defaultUnit || "pcs", gstRate: defaults.defaultGSTRate ?? 18, price: 0 });
    setIsEditing(true);
    setIsCreating(true);
  };

  const [saving, setSaving] = useState(false);
  const handleDelete = async (record: Product) => {
    if (!confirm(`Delete ${record.name}?`)) return;
    try { await fetchApi(`/products/${record.id}`, { method: "DELETE" }); await load(); handleClosePanel(); toast.success("Deleted"); }
    catch (e: any) { toast.error(e.message); }
  };
  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (saving) return;
    setSaving(true);
    try {
      const fields = {
        name: formData.name,
        hsn: formData.hsn,
        price: formData.price,
        description: formData.description ?? "",
        category: formData.category ?? "",
        unit: formData.unit ?? "",
        gstRate: formData.gstRate ?? null,
      };
      if (isCreating) {
        const { gstRate, ...details } = fields;
        await fetchApi("/products", {
          method: "POST", body: { ...details, gst_rate: gstRate },
        });
      } else if (selectedProduct) {
        const body: Record<string, string | number | null> = {};
        for (const key of Object.keys(fields) as Array<keyof typeof fields>) {
          const value = fields[key];
          if (value !== undefined && value !== (selectedProduct[key] ?? (key === "gstRate" ? null : ""))) {
            body[key === "gstRate" ? "gst_rate" : key] = value;
          }
        }
        if (Object.keys(body).length) {
          await fetchApi(`/products/${selectedProduct.id}`, { method: "PATCH", body });
        }
      }
      await load(); handleClosePanel(); toast.success("Saved");
    } catch (error: any) { toast.error(error.message); } finally { setSaving(false); }
  };

  const search = searchTerm.trim().toLowerCase();
  const filteredProducts = products.filter(p =>
    p.name.toLowerCase().includes(search) ||
    p.hsn.includes(search) ||
    p.code?.toLowerCase().includes(search) ||
    p.category?.toLowerCase().includes(search)
  );

  const sortedProducts = [...filteredProducts].sort((a, b) => a.name.localeCompare(b.name));

  return (
    <div className="flex min-h-full flex-col gap-4 bg-slate-100 p-4 lg:h-full lg:min-h-0 lg:flex-row">
      <motion.div
        className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm"
      >
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-slate-50 p-4">
          <h2 className="text-xl font-bold text-slate-800 flex items-center gap-2">
            <Package className="w-5 h-5 text-amber-600" />
            Inventory & Products
          </h2>
          <div className="flex flex-wrap items-center gap-3">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-slate-400" />
              <input
                type="text"
                placeholder="Search by name, code, or HSN…"
                value={searchTerm}
                onChange={(e) => setSearchTerm(e.target.value)}
                className="pl-9 pr-4 py-2 border border-slate-300 rounded-lg text-sm focus:ring-2 focus:ring-amber-500 w-full max-w-72 bg-white"
              />
            </div>
            <motion.button
              whileHover={{ scale: 1.05 }}
              whileTap={{ scale: 0.95 }}
              onClick={handleCreate}
              className="flex items-center gap-2 bg-amber-600 text-white px-4 py-2 rounded-lg text-sm font-medium hover:bg-amber-700 transition-colors shadow-sm"
            >
              <Plus className="w-4 h-4" /> Add Product
            </motion.button>
          </div>
        </div>

        <div className="min-h-0 flex-1 overflow-auto">
          <table className="w-full text-left border-collapse">
            <thead className="sticky top-0 bg-slate-50 border-b border-slate-200 z-10">
              <tr>
                <th className="py-3 px-6 text-sm font-semibold text-slate-600">Product Code</th>
                <th className="py-3 px-6 text-sm font-semibold text-slate-600">Product Name</th>
                <th className="py-3 px-6 text-sm font-semibold text-slate-600">Category</th>
                <th className="py-3 px-6 text-sm font-semibold text-slate-600">HSN Code</th>
                <th className="py-3 px-6 text-sm font-semibold text-slate-600 text-right">Base Price (₹)</th>
                <th className="py-3 px-6 text-sm font-semibold text-slate-600 text-center">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200">
              {sortedProducts.map((p, index) => (
                <motion.tr
                  key={p.id}
                  initial={{ opacity: 0, y: 20 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: index * 0.03 }}
                  className="hover:bg-slate-50 transition-colors cursor-pointer"
                  onClick={() => handleView(p)}
                >
                  <td className="py-3 px-6 text-sm font-mono font-medium text-slate-900">{p.code ?? "—"}</td>
                  <td className="py-3 px-6 text-sm text-slate-800">{p.name}</td>
                  <td className="py-3 px-6 text-sm text-slate-600">
                    <span className="px-2 py-0.5 bg-slate-100 rounded text-xs">{p.category || "N/A"}</span>
                  </td>
                  <td className="py-3 px-6 text-sm text-slate-600 font-mono">{p.hsn}</td>
                  <td className="py-3 px-6 text-sm text-slate-900 font-medium text-right">{p.price.toFixed(2)}</td>
                  <td className="py-3 px-6 text-sm text-center">
                    <div className="flex items-center justify-center gap-2">
                      <button
                        onClick={(e) => { e.stopPropagation(); handleEdit(p); }}
                        type="button"
                        className="rounded-md bg-blue-50 p-2 text-blue-700 hover:bg-blue-100 focus-visible:outline-2 focus-visible:outline-blue-600"
                        title="Edit"
                      >
                        <Edit2 className="w-4 h-4" />
                      </button>
                      <button
                        onClick={(e) => { e.stopPropagation(); handleDelete(p); }}
                        type="button"
                        className="rounded-md bg-red-50 p-2 text-red-700 hover:bg-red-100 focus-visible:outline-2 focus-visible:outline-red-600"
                        title="Delete"
                      >
                        <Trash2 className="w-4 h-4" />
                      </button>
                    </div>
                  </td>
                </motion.tr>
              ))}
            </tbody>
          </table>
          {filteredProducts.length === 0 && (
            <div className="py-16 text-center">
              <Package className="w-16 h-16 text-slate-300 mx-auto mb-4" />
              <p className="text-slate-500">No products found</p>
            </div>
          )}
        </div>
      </motion.div>

      <AnimatePresence>
        {(selectedProduct || isCreating) && (
          <motion.div
            initial={{ opacity: 0, x: 100 }}
            animate={{ opacity: 1, x: 0 }}
            exit={{ opacity: 0, x: 100 }}
            transition={{ type: "spring", stiffness: 300, damping: 30 }}
            className="order-first flex w-full shrink-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm lg:order-none lg:w-[clamp(21rem,34%,30rem)]"
          >
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-slate-50 p-4">
              <h3 className="text-lg font-bold text-slate-800">
                {isCreating ? "New Product" : isEditing ? "Edit Product" : "Product Details"}
              </h3>
              <button onClick={handleClosePanel} aria-label="Close product panel" className="p-1.5 text-slate-400 hover:text-slate-600 hover:bg-slate-100 rounded-md transition-colors">
                <X className="w-5 h-5" />
              </button>
            </div>

            <div className="flex-1 overflow-auto p-6">
              <form className="space-y-5" onSubmit={handleSubmit}>
                {selectedProduct?.code && (
                  <div className="text-sm text-slate-700">
                    Product Code <span className="ml-2 font-mono font-medium">{selectedProduct.code}</span>
                  </div>
                )}
                <div>
                  <label htmlFor="product-name" className="block text-sm font-medium text-slate-700 mb-1">Product Name *</label>
                  <div className="relative">
                    <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                      <Package className="w-4 h-4 text-slate-400" />
                    </div>
                    <input
                      id="product-name"
                      type="text"
                      required
                      maxLength={200}
                      readOnly={!isEditing}
                      value={formData.name || ""}
                      onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                      className={`block w-full pl-9 pr-3 py-2 border rounded-lg text-sm transition-colors ${
                        isEditing ? "border-slate-300 focus:ring-2 focus:ring-amber-500 bg-white" : "border-transparent bg-slate-50 text-slate-700 font-medium"
                      }`}
                    />
                  </div>
                </div>

                <div>
                  <label htmlFor="product-description" className="block text-sm font-medium text-slate-700 mb-1">Description</label>
                  <textarea
                    id="product-description"
                    readOnly={!isEditing}
                    value={formData.description || ""}
                    onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                    rows={3}
                    className={`block w-full px-3 py-2 border rounded-lg text-sm transition-colors resize-none ${
                      isEditing ? "border-slate-300 focus:ring-2 focus:ring-amber-500 bg-white" : "border-transparent bg-slate-50 text-slate-700"
                    }`}
                  />
                </div>

                <div>
                  <label htmlFor="product-hsn" className="block text-sm font-medium text-slate-700 mb-1">HSN Code *</label>
                  <div className="relative">
                    <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                      <Hash className="w-4 h-4 text-slate-400" />
                    </div>
                    <input
                      id="product-hsn"
                      type="text"
                      required
                      maxLength={20}
                      readOnly={!isEditing}
                      value={formData.hsn || ""}
                      onChange={(e) => setFormData({ ...formData, hsn: e.target.value })}
                      className={`block w-full pl-9 pr-3 py-2 border rounded-lg text-sm font-mono transition-colors ${
                        isEditing ? "border-slate-300 focus:ring-2 focus:ring-amber-500 bg-white" : "border-transparent bg-slate-50 text-slate-700"
                      }`}
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label htmlFor="product-price" className="block text-sm font-medium text-slate-700 mb-1">Base Price (₹) *</label>
                    <div className="relative">
                      <div className="absolute inset-y-0 left-0 pl-3 flex items-center pointer-events-none">
                        <DollarSign className="w-4 h-4 text-slate-400" />
                      </div>
                      <input
                        id="product-price"
                        type="number"
                        required
                        step="0.01"
                        min="0"
                        readOnly={!isEditing}
                        value={formData.price ?? ""}
                        onChange={(e) => setFormData({ ...formData, price: e.target.value ? e.target.valueAsNumber : undefined })}
                        className={`block w-full pl-9 pr-3 py-2 border rounded-lg text-sm transition-colors ${
                          isEditing ? "border-slate-300 focus:ring-2 focus:ring-amber-500 bg-white" : "border-transparent bg-slate-50 text-slate-700"
                        }`}
                      />
                    </div>
                  </div>

                  <div>
                    <label htmlFor="product-gst" className="mb-1 block text-sm font-medium text-slate-700">GST Rate (%)</label>
                    <input id="product-gst" type="number" min="0" max="100" step="0.01" readOnly={!isEditing}
                      value={formData.gstRate ?? ""} onChange={e => setFormData({ ...formData, gstRate: e.target.value ? e.target.valueAsNumber : null })}
                      className={`block w-full rounded-lg border px-3 py-2 text-sm transition-colors ${
                        isEditing ? "border-slate-300 focus:ring-2 focus:ring-amber-500 bg-white" : "border-transparent bg-slate-50 text-slate-700 font-medium"
                      }`} />
                  </div>
                </div>
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <label htmlFor="product-category" className="block text-sm font-medium text-slate-700 mb-1">Category</label>
                    <input
                      id="product-category"
                      type="text"
                      readOnly={!isEditing}
                      value={formData.category || ""}
                      onChange={(e) => setFormData({ ...formData, category: e.target.value })}
                      className={`block w-full px-3 py-2 border rounded-lg text-sm transition-colors ${
                        isEditing ? "border-slate-300 focus:ring-2 focus:ring-amber-500 bg-white" : "border-transparent bg-slate-50 text-slate-700"
                      }`}
                    />
                  </div>

                  <div>
                    <label htmlFor="product-unit" className="block text-sm font-medium text-slate-700 mb-1">Unit</label>
                    <input
                      id="product-unit"
                      type="text"
                      maxLength={20}
                      readOnly={!isEditing}
                      value={formData.unit || ""}
                      onChange={(e) => setFormData({ ...formData, unit: e.target.value })}
                      placeholder="pcs, kg, liters"
                      className={`block w-full px-3 py-2 border rounded-lg text-sm transition-colors ${
                        isEditing ? "border-slate-300 focus:ring-2 focus:ring-amber-500 bg-white" : "border-transparent bg-slate-50 text-slate-700"
                      }`}
                    />
                  </div>
                </div>

                {isEditing && (
                  <div className="pt-4 border-t border-slate-200 mt-6 flex gap-3">
                    <button
                      type="button"
                      onClick={handleClosePanel}
                      className="flex-1 bg-slate-100 text-slate-700 px-4 py-2.5 rounded-lg text-sm font-medium hover:bg-slate-200 transition-colors"
                    >
                      Cancel
                    </button>
                    <button
                      type="submit" disabled={saving}
                      className="flex-1 bg-amber-600 text-white px-4 py-2.5 rounded-lg text-sm font-medium hover:bg-amber-700 transition-colors shadow-sm"
                    >
                      {isCreating ? "Save Product" : "Update Product"}
                    </button>
                  </div>
                )}
              </form>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
