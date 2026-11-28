import { useState, useRef } from "react";
import { useNavigate } from "react-router";
import { AnimatePresence } from "motion/react";
import { SplashScreen } from "../components/onboarding/SplashScreen";
import { WelcomeScreen } from "../components/onboarding/WelcomeScreen";
import { AuthScreen } from "../components/onboarding/AuthScreen";
import { ShopSetupScreen, type ShopSetupData } from "../components/onboarding/ShopSetupScreen";
import { LanguageScreen } from "../components/onboarding/LanguageScreen";
import { PreparingScreen } from "../components/onboarding/PreparingScreen";
import { fetchApi } from "../../lib/api";

type Step = "splash" | "welcome" | "auth" | "setup" | "language" | "preparing" | "recovery";

const EMPTY_SHOP: ShopSetupData = {
  shopName: "",
  ownerName: "",
  phone: "",
  gstin: "",
  address: "",
};

export function Onboarding() {
  const navigate = useNavigate();
  const [step, setStep] = useState<Step>("splash");
  const [isNewUser, setIsNewUser] = useState(true);
  const [shopData, setShopData] = useState<ShopSetupData>({ ...EMPTY_SHOP });
  const [language, setLanguage] = useState("English");
  
  // Store auth credentials temporarily
  const busy = useRef(false);
  const [recoveryKey, setRecoveryKey] = useState("");
  const [setupError, setSetupError] = useState("");
  const [authCreds, setAuthCreds] = useState({ username: "", password: "" });

  const handleSplashComplete = () => {
    // Just default to welcome instead of local storage checking
    setStep("welcome");
  };

  const handleGetStarted = () => {
    setIsNewUser(true);
    setStep("auth");
  };

  const handleSignIn = () => {
    navigate("/login");
  };

  const handleAuthComplete = (username?: string, password?: string) => {
    if (username && password) {
      setAuthCreds({ username, password });
    }
    
    if (isNewUser) {
      setStep("setup");
    } else {
      setStep("preparing");
    }
  };

  const handleSetupComplete = (data: ShopSetupData) => {
    setShopData(data);
    setStep("language");
  };

  const handleLanguageComplete = (lang: string) => {
    setLanguage(lang);
    setStep("preparing");
  };

  const handlePreparingComplete = async () => {
    if (busy.current) return;
    busy.current = true;
    setSetupError("");
    try {
      if (isNewUser && authCreds.username && authCreds.password && !sessionStorage.getItem("setup_account_created")) {
        // 1. Create Admin User & Generate JWT
        const loginRes = await fetchApi("/auth/setup", {
          method: "POST",
          body: {
            username: authCreds.username,
            password: authCreds.password
          }
        });
        
        // Save the JWT
        localStorage.setItem("shopmanager_token", loginRes.access_token);
        sessionStorage.setItem("setup_account_created", "true");
        setRecoveryKey(loginRes.recovery_key);
      }
      {
        
        // 2. Save Business Settings
        await fetchApi("/settings", {
          method: "PUT",
          body: {
            settings: { shop: { businessName: shopData.shopName, ownerName: shopData.ownerName, phone: shopData.phone, address: shopData.address }, gst: { gstin: shopData.gstin, state: "Kerala", stateCode: "32" }, language, setupComplete: true }
          }
        });
      }

      // Remove the deprecated local storage flag dependency
      localStorage.removeItem("shopmanager_onboarded");
      
      // Navigate to dashboard
      await fetchApi("/settings");
      sessionStorage.removeItem("setup_account_created");
      setStep("recovery");
    } catch (err) {
      console.error("Failed to complete onboarding:", err);
      // In a real app we'd show a toast error here
      setStep("setup");
      setSetupError(err instanceof Error ? err.message : "Setup failed. Retry to continue.");
    } finally { busy.current = false; }
  };

  return (
    <div className="relative" style={{ fontFamily: "'Plus Jakarta Sans', 'Inter', sans-serif" }}>
      {setupError && <div role="alert" className="p-6 bg-red-50">{setupError}<button onClick={handlePreparingComplete} className="ml-4 underline">Retry setup</button></div>}
      {step === "recovery" && <div className="min-h-screen flex items-center justify-center"><div className="p-8 max-w-lg bg-white border rounded-xl"><h1>Save your recovery key</h1><p>This key lets you reset a forgotten password. Store it somewhere safe.</p><pre className="my-6 p-4 bg-slate-100 select-all">{recoveryKey || "Account already created. Use your saved recovery key."}</pre><button onClick={() => navigate("/", {replace: true})} className="px-4 py-2 bg-blue-600 text-white rounded">I have saved my key — open shop</button></div></div>}
      <AnimatePresence mode="wait">
        {step === "splash" && (
          <SplashScreen key="splash" onComplete={handleSplashComplete} />
        )}
        {step === "welcome" && (
          <WelcomeScreen
            key="welcome"
            onGetStarted={handleGetStarted}
            onSignIn={handleSignIn}
          />
        )}
        {step === "auth" && (
          <AuthScreen key="auth" onComplete={handleAuthComplete} isNewUser={isNewUser} />
        )}
        {step === "setup" && (
          <ShopSetupScreen
            key="setup"
            onComplete={handleSetupComplete}
            initialData={shopData}
          />
        )}
        {step === "language" && (
          <LanguageScreen
            key="language"
            onComplete={handleLanguageComplete}
            initialLanguage={language}
          />
        )}
        {step === "preparing" && (
          <PreparingScreen key="preparing" onComplete={handlePreparingComplete} />
        )}
      </AnimatePresence>
    </div>
  );
}
